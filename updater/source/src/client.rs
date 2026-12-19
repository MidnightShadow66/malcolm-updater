use super::*;
use rustls::pki_types::ServerName;
use serde_json::json;
use std::{
    io::ErrorKind,
    net::SocketAddr,
    path::PathBuf,
    sync::Arc,
    thread,
    time::{SystemTime, UNIX_EPOCH},
};

/// TLS ALPN name of protocol 2 (0.7.17): several requests per connection, and every reply starts with
/// a kind byte, 0 for data or 1 for a pause. A sender that does not choose it (0.7.16 and older)
/// gets protocol 1: one request per connection, bare replies.
const ALPN: &[u8] = b"malcolm-updater/2";
const MAX_PAUSE: usize = 1024;

// Transfer windows, rates and data caps are Malcolm's: its sender enforces them per Hedgehog
// (Settings → Transfer profiles). Since 0.7.16 the client has no limits of its own.
struct Client {
    tls: Arc<rustls::ClientConfig>,
    address: SocketAddr,
    name: ServerName<'static>,
    root: PathBuf,
    installed: [u32; 3],
    architecture: String,
    key: VerifyingKey,
    /// This poll's connection while the sender speaks protocol 2; closed between polls.
    connection: Option<Connection>,
}

struct Connection {
    stream: rustls::StreamOwned<rustls::ClientConnection, TcpStream>,
    v2: bool,
}

/// The sender's answer: data, or "not now" with when to ask again (protocol 2 only).
enum Reply {
    Data(Vec<u8>),
    Pause(Pause),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Pause {
    reason: String,
    retry_after: u64,
}

fn reply(mut frame: Vec<u8>) -> Result<Reply> {
    ensure!(!frame.is_empty(), "reply without kind");
    match frame.remove(0) {
        0 => Ok(Reply::Data(frame)),
        1 => {
            ensure!(frame.len() <= MAX_PAUSE, "oversized pause reply");
            Ok(Reply::Pause(serde_json::from_slice(&frame)?))
        }
        kind => anyhow::bail!("unknown reply kind {kind}"),
    }
}

fn optional_read(path: &Path) -> Result<Option<Vec<u8>>> {
    match fs::read(path) {
        Ok(bytes) => Ok(Some(bytes)),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.into()),
    }
}

// Write, fsync and rename: after a crash the file is either whole or unchanged.
fn atomic_write(path: &Path, bytes: &[u8]) -> Result<()> {
    let temporary = path.with_extension("partial");
    let mut out = fs::File::create(&temporary)?;
    out.write_all(bytes)?;
    out.sync_all()?;
    fs::rename(temporary, path)?;
    fs::File::open(path.parent().context("missing parent")?)?.sync_all()?;
    Ok(())
}

impl Client {
    fn connect(&self) -> Result<Connection> {
        let mut socket = TcpStream::connect_timeout(&self.address, Duration::from_secs(10))?;
        socket_timeout(&socket)?;
        let mut tls = rustls::ClientConnection::new(self.tls.clone(), self.name.clone())?;
        // Finish the handshake first: the protocol the sender chose decides how to talk to it.
        while tls.is_handshaking() {
            tls.complete_io(&mut socket)?;
        }
        let v2 = tls.alpn_protocol() == Some(ALPN);
        Ok(Connection {
            stream: rustls::StreamOwned::new(tls, socket),
            v2,
        })
    }

    /// One request and its reply, on the kept connection or a new one.
    fn exchange(&mut self, request: &Request, maximum: usize) -> Result<Reply> {
        let mut connection = match self.connection.take() {
            Some(connection) => connection,
            None => self.connect()?,
        };
        send(&mut connection.stream, &serde_json::to_vec(request)?)?;
        if !connection.v2 {
            // Protocol 1: the sender closes after this reply.
            return Ok(Reply::Data(receive(&mut connection.stream, maximum)?));
        }
        let answer = reply(receive(&mut connection.stream, maximum + 1)?)?;
        self.connection = Some(connection);
        Ok(answer)
    }

    /// A request on this poll's connection. When a kept connection has gone (the sender restarted
    /// or closed it when idle, or the network dropped it, also in the middle of a chunk), connect
    /// once more and ask again; a chunk then starts again from the checkpoint. Not an error.
    fn request(&mut self, request: Request, maximum: usize) -> Result<Reply> {
        let kept = self.connection.is_some();
        match self.exchange(&request, maximum) {
            Err(error) if kept && error.downcast_ref::<std::io::Error>().is_some() => {
                event("reconnect", json!({"error":error.to_string()}));
                self.exchange(&request, maximum)
            }
            result => result,
        }
    }

    /// A request that must be answered now (poll, staging report); a pause there is an error.
    fn data(&mut self, request: Request, maximum: usize) -> Result<Vec<u8>> {
        match self.request(request, maximum)? {
            Reply::Data(bytes) => Ok(bytes),
            Reply::Pause(pause) => anyhow::bail!("unexpected pause ({})", pause.reason),
        }
    }

    /// Close this poll's connection politely (TLS close_notify); the sender then ends it at once.
    fn close(&mut self) {
        if let Some(mut connection) = self.connection.take() {
            connection.stream.conn.send_close_notify();
            let _ = connection.stream.flush();
        }
    }

    /// One poll: the offer, then every missing chunk and the staging report, over one connection
    /// with protocol 2. Some(pause) when the sender said "not now".
    fn step(&mut self) -> Result<Option<Pause>> {
        let bytes = self.data(Request::Poll, MAX_MANIFEST)?;
        if bytes.is_empty() {
            return Ok(None);
        }
        let envelope: Envelope = serde_json::from_slice(&bytes)?;
        let manifest = envelope.verify(&self.key)?;
        ensure!(
            manifest.product == "hedgehog" && manifest.architecture == self.architecture,
            "release target mismatch"
        );
        let offered = version(&manifest.version)?;
        ensure!(
            offered > self.installed,
            "release would downgrade or replace installed version"
        );
        let id = digest(&hex::decode(&envelope.manifest_hex)?);
        // Anti-rollback: never an older release, nor another manifest for the same version, even if signed.
        let high_water = self.root.join("highest-offer.json");
        if let Some(bytes) = optional_read(&high_water)? {
            let (version, previous_id): (String, String) = serde_json::from_slice(&bytes)?;
            let previous = super::version(&version)?;
            ensure!(
                offered > previous || (offered == previous && previous_id == id),
                "older or conflicting signed release"
            );
        }
        atomic_write(&high_water, &serde_json::to_vec(&(&manifest.version, &id))?)?;
        let package = self.root.join(&id);
        fs::create_dir_all(&package)?;
        fs::File::open(&self.root)?.sync_all()?;
        let archive = package.join(&manifest.filename);
        let partial = package.join("archive.partial");
        let offset_path = package.join("offset.json");
        let receipt_ack = package.join("receipt-ack");
        if archive.is_file() {
            // receipt-ack records a completed local full-archive check. It is not proof that
            // the host still holds the receipt: a Malcolm restore or re-enrollment loses it.
            // While the host still offers this approved manifest, re-report so both converge.
            // The installer verifies the archive SHA-256 again before any use.
            if !receipt_ack.is_file() {
                ensure!(
                    file_digest(&archive)? == manifest.sha256,
                    "staged archive checksum mismatch"
                );
            }
            self.report_staged(&id, &manifest.sha256, &receipt_ack)?;
            return Ok(None);
        }
        let mut out = fs::OpenOptions::new()
            .create(true)
            .truncate(false)
            .read(true)
            .write(true)
            .open(&partial)?;
        let stored = optional_read(&offset_path)?
            .map(|data| serde_json::from_slice::<usize>(&data))
            .transpose()?
            .unwrap_or(0);
        ensure!(stored <= manifest.chunks.len(), "invalid checkpoint");
        let committed = (stored as u64 * manifest.chunk_bytes as u64).min(manifest.size);
        ensure!(
            out.metadata()?.len() >= committed,
            "checkpoint exceeds archive length"
        );
        out.set_len(committed)?;
        use std::io::{Seek, SeekFrom};
        out.seek(SeekFrom::Start(committed))?;
        for index in stored..manifest.chunks.len() {
            let size = manifest.chunk_len(index);
            let chunk = match self.request(
                Request::Chunk {
                    manifest: id.clone(),
                    index,
                },
                size,
            )? {
                Reply::Data(chunk) => chunk,
                // Outside the window, limit reached or sender busy: resume here after the pause.
                Reply::Pause(pause) => return Ok(Some(pause)),
            };
            ensure!(
                chunk.len() == size && digest(&chunk) == manifest.chunks[index],
                "invalid or unauthorized chunk"
            );
            out.write_all(&chunk)?;
            out.sync_data()?;
            atomic_write(&offset_path, &serde_json::to_vec(&(index + 1))?)?;
            event(
                "chunk_verified",
                json!({"manifest":id,"index":index,"bytes":size}),
            );
        }
        out.sync_all()?;
        if file_digest(&partial)? != manifest.sha256 {
            atomic_write(&offset_path, b"0")?;
            anyhow::bail!("final SHA-256 mismatch; next attempt restarts archive");
        }
        atomic_write(&package.join("envelope.json"), &bytes)?;
        fs::rename(&partial, &archive)?;
        fs::File::open(&package)?.sync_all()?;
        event(
            "download_verified",
            json!({"manifest":id,"archive":manifest.filename}),
        );
        self.report_staged(&id, &manifest.sha256, &receipt_ack)?;
        Ok(None)
    }

    fn report_staged(&mut self, id: &str, sha256: &str, ack: &Path) -> Result<()> {
        let reply = self.data(
            Request::Staged {
                manifest: id.to_owned(),
                sha256: sha256.to_owned(),
            },
            16,
        )?;
        ensure!(reply == b"staged", "host did not acknowledge staging");
        atomic_write(ack, b"staged")?;
        Ok(())
    }
}

pub fn run() -> Result<()> {
    let mut config = rustls::ClientConfig::builder()
        .with_root_certificates(roots()?)
        .with_client_auth_cert(certs("TLS_CERT")?, private_key()?)?;
    config.alpn_protocols = vec![ALPN.to_vec()];
    let tls = Arc::new(config);
    let root = PathBuf::from(value("UPDATER_DATA")?);
    fs::create_dir_all(&root)?;
    let lock = fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(root.join("client.lock"))?;
    lock.try_lock()?;
    let mut client = Client {
        tls,
        root,
        address: value("UPDATER_ADDRESS")?.parse()?,
        name: ServerName::try_from(value("UPDATER_SERVER_NAME")?)?,
        installed: version(&value("INSTALLED_VERSION")?)?,
        architecture: match env::consts::ARCH {
            "x86_64" => "amd64".into(),
            "aarch64" => "arm64".into(),
            arch => anyhow::bail!("unsupported architecture {arch}"),
        },
        key: key()?,
        connection: None,
    };
    let interval = number("POLL_SECONDS", 60)?;
    ensure!(
        (1..=3600).contains(&interval),
        "POLL_SECONDS must be 1..=3600"
    );
    let mut backoff = interval;
    let mut paused = String::new(); // reason of the pause already logged
    loop {
        let wait = match client.step() {
            Ok(Some(pause)) => {
                // Not now: wait as the sender says, clamped to 1-3600 s. Not an error,
                // so the error backoff does not grow; logged once per reason.
                if pause.reason != paused {
                    event(
                        "transfer_paused",
                        json!({"reason":pause.reason,"retry_after":pause.retry_after}),
                    );
                    paused = pause.reason;
                }
                backoff = interval;
                pause.retry_after.clamp(1, 3600)
            }
            Ok(None) => {
                paused.clear();
                backoff = interval;
                interval
            }
            Err(error) => {
                event("client_retry", json!({"error":error.to_string()}));
                backoff = (backoff * 2).min(interval.max(300));
                backoff
            }
        };
        client.close();
        let tick = SystemTime::now().duration_since(UNIX_EPOCH)?.subsec_nanos() as u64;
        thread::sleep(Duration::from_millis(wait * 1000 + tick % 1000));
    }
}
