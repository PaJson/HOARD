import pytest

from hoard.gog_names import base_installer, read_installer, version_of


@pytest.mark.parametrize("name, slug, version, build, bits", [
    ("setup_factorio_2.1.25_(95510).exe", "factorio", "2.1.25", "95510", None),
    ("setup_tennis_manager_2022_2.3.5_(64bit)_(59263).exe", "tennis_manager_2022", "2.3.5", "59263", "64bit"),
    ("setup_canon_-_legend_of_the_new_gods_1.0a_(74867).exe", "canon_-_legend_of_the_new_gods", "1.0a", "74867", None),
    ("setup_rollercoaster_tycoon_classic_2.13.665_gog_v1_(91136).exe", "rollercoaster_tycoon_classic", "2.13.665",
     "91136", None),
    ("setup_in_stars_and_time_v1.0.6.3_(74559).exe", "in_stars_and_time", "1.0.6.3", "74559", None),
    ("setup_astral_ascent_v1405-release_(94479).exe", "astral_ascent", "1405-release", "94479", None),
    ("setup_konung2_2.0.0.3.exe", "konung2", "2.0.0.3", None, None),
    ("setup_crosscode_1.4.2-3.exe", "crosscode", "1.4.2-3", None, None),
    ("setup_infinifactory_1.0_(a)_(43189).exe", "infinifactory", "1.0", "43189", None),
])
def test_an_installer_name_gives_slug_version_and_build(name, slug, version, build, bits):
    found = read_installer(name)
    assert found and (found.slug, found.version, found.build, found.bits) == (slug, version, build, bits)


@pytest.mark.parametrize("name", [
    "setup_gravity_circuit_1_2_2b_win_(91311).exe",
    "setup_flowstone_saga_163f_(85681).exe",
    "setup_inside_10_(16955).exe",
])
def test_a_name_without_a_trusted_version_has_none(name):
    # Lone numbers belong to slugs ("Inside 10"): better no version than a wrong one.
    found = read_installer(name)
    assert found and found.version is None


@pytest.mark.parametrize("name", [
    "patch_baldurs_gate_enhanced_edition_2.7.3.0_(91408)_to_2.7.3.0-s_(91863).exe",
    "setup_x_1.0_(1)-1.bin", "KingmakerSetup.exe", "setup_x_1.0_(1).exe.md5"])
def test_other_files_are_not_installers(name):
    assert read_installer(name) is None


def test_the_game_is_the_installer_its_dlc_names_are_built_on():
    names = ["setup_against_the_storm_-_keepers_of_the_stone_1.11.5r_(95023).exe",
             "setup_against_the_storm_1.11.5r_(95023).exe",
             "setup_against_the_storm_-_nightwatchers_1.11.5r_(95023).exe",
             "setup_against_the_storm_1.11.5r_(95023)-1.bin"]
    assert version_of(names) == "1.11.5r"
    # DLC that only repeat the name after `_-_`, as expansions of some publishers do.
    found = [read_installer(n) for n in ["setup_europa_universalis_iv_1.37.4_(1).exe",
                                          "setup_expansion_-_europa_universalis_iv_dharma_1.37.4_(1).exe"]]
    base = base_installer([i for i in found if i])
    assert base and base.slug == "europa_universalis_iv"


def test_a_folder_of_several_games_has_no_version():
    names = ["setup_baldurs_gate_enhanced_edition_2.7.3.0_(64bit)_(91408).exe",
             "setup_baldurs_gate_siege_of_dragonspear_2.7.3.0_(64bit)_(91408).exe"]
    assert version_of(names) is None
    assert version_of(["readme.txt"]) is None


def test_unrelated_names_fall_back_to_the_installer_that_is_far_bigger():
    from hoard.gog_names import split_folder

    names = ["setup_baldurs_gate_3_1.0_(1).exe", "setup_baldurs_gate_3_1.0_(1)-1.bin", "setup_bg3_toolkit_data_1.0_(1).exe",
             "setup_baldurs_gate_3_digital_deluxe_upgrade_1.0_(1).exe"]
    sizes = {names[0]: 1, names[1]: 4000, names[2]: 1400, names[3]: 10}
    parts = split_folder(names, sizes)
    assert parts and parts[0].is_base and parts[0].installer.name == names[0] and parts[0].files == sorted(names[:2])
    assert [p.is_base for p in parts] == [True, False, False]
    # Without sizes the names cannot say.
    assert split_folder(names) is None


def test_installers_of_about_the_same_size_stay_unclear():
    from hoard.gog_names import split_folder

    names = ["setup_chapter_one_1.0_(1).exe", "setup_chapter_two_1.0_(2).exe"]
    assert split_folder(names, {names[0]: 900, names[1]: 1000}) is None
    assert split_folder(names, {}) is None
