"""Independent SD package audit against a small synthetic package (no Sony data)."""
import zlib

import pytest

from a7m4.patching import new_keypair
from test_bodydata_verifykey import write_container
from tools.bodydata_verifykey import keys
from tools.verify_sd_package import verify

TEMPLATES = [f"template-{index:02}.bin" for index in range(32)]
# Released packages also list one file that is not a .bin template.
EXTRA = "MainDest.txt"


def manifest(files, damaged=None):
    rows = []
    for name, content in files.items():
        crc = zlib.crc32(content) ^ (name == damaged)
        rows.append(f"0,{crc:08x},{len(content):08x},1a4,0,3e8,root,root,-1,-1,{name},")
    return "\n".join(rows).encode("ascii")


def audit(tmp_path, listed, *, stored=None, damaged=None, boot=b"WBI3"):
    pair = new_keypair(tmp_path / "keys")
    image, updater = {"dev/nflasha5": boot + bytes(60)}, {"dev/nflasha1": b"synthetic-updater"}
    backup = {name: name.encode("ascii") for name in stored or listed}
    members = [("0110_backup/" + name, content) for name, content in backup.items()]
    members += [("0111_backup_sum/backup.sum", manifest({n: backup[n] for n in listed}, damaged))]
    for folder, summary, files in (("0400_updater/", "0401_updater_sum/updater.sum", updater),
                                   ("0700_part_image/", "0701_part_image_sum/part_image.sum", image)):
        members += [(folder + name, content) for name, content in files.items()] + [(summary, manifest(files))]
    package, plain = tmp_path / "synthetic.dat", tmp_path / "plain.bin"
    plain.write_bytes(write_container(package, keys.load_private(pair["private_key"]), members))
    with open(pair["public_key"], "rb") as public:
        return verify(package, plain, public.read())


def test_package_listing_an_extra_backup_file_passes_and_checks_it(tmp_path):
    result = audit(tmp_path, TEMPLATES + [EXTRA])
    assert result["rsa_signature_verified"] is True
    assert "0110_backup/" + EXTRA in result["backup_templates_crc_verified"]


def test_template_missing_from_the_manifest_is_refused(tmp_path):
    with pytest.raises(ValueError, match="Incomplete backup template CRC manifest"):
        audit(tmp_path, TEMPLATES[1:] + [EXTRA], stored=TEMPLATES + [EXTRA])


@pytest.mark.parametrize("name", [TEMPLATES[0], EXTRA])
def test_wrong_checksum_is_refused_for_templates_and_extra_files(tmp_path, name):
    with pytest.raises(ValueError, match="Image CRC: 0110_backup/" + name):
        audit(tmp_path, TEMPLATES + [EXTRA], damaged=name)


def test_other_warm_boot_marker_names_the_option_to_use(tmp_path):
    with pytest.raises(ValueError, match="WBI4.*--warm-boot-marker"):
        audit(tmp_path, TEMPLATES, boot=b"WBI4")


def test_unsupported_warm_boot_marker_does_not_suggest_another_option(tmp_path):
    with pytest.raises(ValueError, match="WBI2") as stopped:
        audit(tmp_path, TEMPLATES, boot=b"WBI2")
    assert "--warm-boot-marker" not in str(stopped.value)
