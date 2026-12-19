# Official Malcolm migration fixtures

These public source snapshots are from https://github.com/idaholab/Malcolm.
They preserve exact tagged configuration templates, migration rules and the
three Python source files containing the reviewed migration functions.

Each version includes PROVENANCE.json with tag, Git tree SHA, original raw
source URLs, byte counts and SHA-256 digests. LICENSE.txt and NOTICE.txt are exact copies supplied by each upstream tag.
Retrieved 2026-12-03. These are configuration-only test fixtures, not a complete
Malcolm checkout, runtime container or signed upstream attestation.

The production oracle executes only reviewed function segments in a private
configuration copy. It never imports these complete modules. Configuration
values in these fixtures are public upstream defaults; test customizations are
synthetic and are not customer secrets.

26.10.0 changes native empty-value mapping and source-template fallback semantics.
Earlier releases share the older function. The supported upgrade matrix tests
26.06.1, 26.07.0, 26.08.0 and 26.09.0 sources against the 26.10.0 target.

License and notice files are included for every fixture version and their
hashes are part of the per-version provenance inventory. Copyright statements
inside the original Python files remain intact. The tagged 26.06.1 license text
differs from the text in 26.07.0 through 26.10.0; each is preserved as supplied.
