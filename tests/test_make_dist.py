import zipfile

from tools.make_dist import build


def test_the_zip_has_the_app_without_a_top_folder_or_server_files(tmp_path):
    names = set(zipfile.ZipFile(build("HEAD", tmp_path)).namelist())
    assert {"compose.yaml", "update.sh", "hoard/main.py"} <= names
    assert not any(n.startswith(("data/", "tests/", ".github/")) or n in {".env", "config/folder-agent.toml"}
                   for n in names)
