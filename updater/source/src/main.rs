// The Hedgehog's download client. Malcolm's side of the protocol is scripts/policy_server.py.
mod client;

use anyhow::{ensure, Context, Result};
use ed25519_dalek::{Signature, VerifyingKey};
use rustls::pki_types::{pem::PemObject, CertificateDer, PrivateKeyDer};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    io::{Read, Write},
    net::TcpStream,
    path::Path,
    time::Duration,
};

const MAX_CHUNK: usize = 4 * 1024 * 1024;
const MAX_MANIFEST: usize = 8 * 1024 * 1024;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    schema: u8,
    product: String,
    version: String,
    architecture: String,
    filename: String,
    size: u64,
    sha256: String,
    chunk_bytes: usize,
    chunks: Vec<String>,
}

fn version(value: &str) -> Result<[u32; 3]> {
    let mut parts = value.split('.');
    let mut parsed = [0; 3];
    for index in &mut parsed {
        let part = parts
            .next()
            .context("expected three numeric version components")?;
        ensure!(
            !part.is_empty() && part.len() <= 10 && part.bytes().all(|b| b.is_ascii_digit()),
            "invalid version component"
        );
        *index = part.parse()?;
    }
    ensure!(
        parts.next().is_none(),
        "expected three numeric version components"
    );
    Ok(parsed)
}

impl Manifest {
    fn validate(&self) -> Result<()> {
        ensure!(self.schema == 1, "unsupported manifest schema");
        version(&self.version)?;
        ensure!(
            matches!(self.product.as_str(), "malcolm" | "hedgehog"),
            "unsupported product"
        );
        ensure!(
            matches!(self.architecture.as_str(), "amd64" | "arm64"),
            "unsupported architecture"
        );
        ensure!(
            self.filename.len() <= 180
                && self.filename.starts_with(&format!("{}_", self.product))
                && self.filename.ends_with("_images.tar.xz")
                && self.filename.len() > self.product.len() + "_".len() + "_images.tar.xz".len()
                && self
                    .filename
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b)),
            "invalid archive filename"
        );
        ensure!(
            (64 * 1024..=MAX_CHUNK).contains(&self.chunk_bytes),
            "invalid chunk size"
        );
        ensure!(
            self.size > 0 && self.size <= 128 * 1024 * 1024 * 1024,
            "invalid archive size"
        );
        ensure!(
            self.size.div_ceil(self.chunk_bytes as u64) == self.chunks.len() as u64,
            "invalid chunk count"
        );
        ensure!(
            valid_digest(&self.sha256) && self.chunks.iter().all(|value| valid_digest(value)),
            "invalid digest"
        );
        Ok(())
    }

    fn chunk_len(&self, index: usize) -> usize {
        (self.size - index as u64 * self.chunk_bytes as u64).min(self.chunk_bytes as u64) as usize
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Envelope {
    manifest_hex: String,
    signature_hex: String,
}

impl Envelope {
    fn verify(&self, key: &VerifyingKey) -> Result<Manifest> {
        let raw = hex::decode(&self.manifest_hex)?;
        let signature = Signature::from_slice(&hex::decode(&self.signature_hex)?)?;
        // Strict Ed25519: rejects malleable signatures and weak keys.
        key.verify_strict(&raw, &signature)?;
        let manifest: Manifest = serde_json::from_slice(&raw)?;
        manifest.validate()?;
        Ok(manifest)
    }
}

fn valid_digest(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn digest(bytes: &[u8]) -> String {
    hex::encode(Sha256::digest(bytes))
}

fn file_digest(path: &Path) -> Result<String> {
    let mut hash = Sha256::new();
    std::io::copy(&mut fs::File::open(path)?, &mut hash)?;
    Ok(hex::encode(hash.finalize()))
}

fn key() -> Result<VerifyingKey> {
    let raw = hex::decode(value("SIGNING_PUBLIC_KEY_HEX")?)?;
    Ok(VerifyingKey::from_bytes(&raw.try_into().map_err(
        |_| anyhow::anyhow!("expected 32-byte public key"),
    )?)?)
}

fn value(name: &str) -> Result<String> {
    env::var(name).with_context(|| format!("missing {name}"))
}

fn number(name: &str, default: u64) -> Result<u64> {
    match env::var(name) {
        Ok(value) => Ok(value.parse().with_context(|| name.to_owned())?),
        Err(env::VarError::NotPresent) => Ok(default),
        Err(error) => Err(error.into()),
    }
}

fn certs(name: &str) -> Result<Vec<CertificateDer<'static>>> {
    let certs =
        CertificateDer::pem_file_iter(value(name)?)?.collect::<std::result::Result<Vec<_>, _>>()?;
    ensure!(!certs.is_empty(), "empty certificate file");
    Ok(certs)
}

fn private_key() -> Result<PrivateKeyDer<'static>> {
    Ok(PrivateKeyDer::from_pem_file(value("TLS_KEY")?)?)
}

fn roots() -> Result<rustls::RootCertStore> {
    let mut roots = rustls::RootCertStore::empty();
    for certificate in certs("TLS_CA")? {
        roots.add(certificate)?;
    }
    Ok(roots)
}

fn socket_timeout(socket: &TcpStream) -> Result<()> {
    let timeout = Some(Duration::from_secs(20));
    socket.set_read_timeout(timeout)?;
    socket.set_write_timeout(timeout)?;
    Ok(())
}

#[derive(Serialize)]
#[serde(tag = "operation", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Poll,
    Staged { manifest: String, sha256: String },
    Chunk { manifest: String, index: usize },
}

// Frame: 4-byte big-endian length, then the body (as agent_wire.read_frame on Malcolm).
fn send(stream: &mut impl Write, body: &[u8]) -> Result<()> {
    stream.write_all(&u32::try_from(body.len())?.to_be_bytes())?;
    stream.write_all(body)?;
    stream.flush()?;
    Ok(())
}

fn receive(stream: &mut impl Read, maximum: usize) -> Result<Vec<u8>> {
    let mut length = [0; 4];
    stream.read_exact(&mut length)?;
    let length = u32::from_be_bytes(length) as usize;
    ensure!(length <= maximum, "frame exceeds limit");
    let mut body = vec![0; length];
    stream.read_exact(&mut body)?;
    Ok(body)
}

fn event(name: &str, fields: serde_json::Value) {
    println!(
        "{}",
        serde_json::json!({"time": time::OffsetDateTime::now_utc().format(&time::format_description::well_known::Rfc3339).ok(), "event": name, "data": fields})
    );
}

fn main() -> Result<()> {
    match value("MALCOLM_PROFILE")?.as_str() {
        "hedgehog" => client::run(),
        "malcolm" => anyhow::bail!(
            "on Malcolm the sender is policy_server.py; this binary is the Hedgehog client"
        ),
        _ => anyhow::bail!("MALCOLM_PROFILE must be malcolm or hedgehog"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compares_malcolm_calendar_versions_numerically() {
        assert!(version("26.06.0").unwrap() < version("26.10.0").unwrap());
        assert_eq!(version("26.06.0").unwrap(), version("26.6.0").unwrap());
        assert!(version("26.06.0-rc1").is_err());
        assert!(version("26.06.0.1").is_err());
    }

    #[test]
    fn rejects_oversized_frame_before_reading_body() {
        let header = 1025_u32.to_be_bytes();
        assert!(receive(&mut &header[..], 1024).is_err());
    }
}
