"""#1381: the accepted secret-on-argv exceptions, pinned site by site.

Any host user can read process arguments. The maintainer accepted two kinds on
2026-12-04, documented in the backup and MinIO READMEs: the backup HMAC key on
`openssl -macopt` (no stdin or file form) and the MinIO service-account secret on
`mc admin user svcacct --secret-key` (flag value only). On 2026-12-18 the owner
accepted two more HMAC sites for the signed Storage manifest (#1033): its signing
in `backup-all.sh` and its check in `restore-storage.sh`. A new site fails here.
Since #1363 `database-snapshots.sh` has one site: its two signatures and the
retention check of the publication marker share one function.
"""
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

_HMAC_ARGV_SITES = {
    "backup-all.sh": 3,
    "database-snapshots.sh": 1,
    "restore-databases.sh": 1,
    "restore-postgres.sh": 2,
    "restore-storage.sh": 1,
}


def test_backup_hmac_argv_sites_are_the_accepted_eight():
    scripts = REPO / "services/backup/init/scripts"
    found = {}
    for script in sorted(scripts.glob("*.sh")):
        text = script.read_text(encoding="utf-8")
        assert "-hmac" not in text, f"{script.name}: use no -hmac form"
        assert text.count("-macopt") == text.count('-macopt "hexkey:'), script.name
        if "hexkey:" in text:
            found[script.name] = text.count("hexkey:")
    assert found == _HMAC_ARGV_SITES


def test_minio_svcacct_secret_key_argv_sites_are_the_accepted_two():
    text = (REPO / "services/minio/init/scripts/init-minio.sh").read_text(encoding="utf-8")
    sites = [line for line in text.splitlines() if line.strip() == '--secret-key "$secret" \\']
    assert len(sites) == 2
