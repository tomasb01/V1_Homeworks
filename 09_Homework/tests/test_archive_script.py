"""scripts/archive_recipe.sh: "deleting" a recipe moves it to the archive, it never destroys it."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def project(tmp_path):
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "archive_recipe.sh", tmp_path / "scripts")
    (tmp_path / "recipes").mkdir()
    (tmp_path / "recipes" / "gulas.md").write_text("# Guláš\n")
    return tmp_path


def archive(project, name):
    return subprocess.run(["bash", "scripts/archive_recipe.sh", name], cwd=project, capture_output=True, text=True)


def test_the_recipe_moves_to_the_archive_and_keeps_its_content(project):
    done = archive(project, "gulas.md")
    assert done.returncode == 0 and "archiv" in done.stdout
    assert not (project / "recipes" / "gulas.md").exists()
    [moved] = (project / "recipes" / "_archive").glob("gulas-*.md")
    assert moved.read_text() == "# Guláš\n"


def test_a_missing_recipe_changes_nothing(project):
    done = archive(project, "neexistuje.md")
    assert done.returncode == 1 and "neexistuje" in done.stderr and (project / "recipes" / "gulas.md").exists()


@pytest.mark.parametrize("name", ["../scripts/archive_recipe.sh", "gulas", "Gulas.md", "a b.md", "", "-rf", "gulas.md/../x.md"])
def test_a_bad_name_is_refused(project, name):
    done = archive(project, name)
    assert done.returncode == 2 and (project / "recipes" / "gulas.md").exists()


def test_the_list_shows_every_recipe_with_its_title_and_can_filter(project):
    (project / "recipes" / "palacinky.md").write_text("# Palačinky\n\nvejce, mléko\n")
    (project / "recipes" / "gulas.md").write_text("# Guláš\n\nhovězí\n")
    shutil.copy(ROOT / "scripts" / "list_recipes.sh", project / "scripts")
    run = lambda *a: subprocess.run(["bash", "scripts/list_recipes.sh", *a], cwd=project, capture_output=True, text=True).stdout
    assert run().splitlines() == ["recipes/gulas.md: Guláš", "recipes/palacinky.md: Palačinky"]
    assert run("VEJCE").splitlines() == ["recipes/palacinky.md: Palačinky"]
    assert run("kaviár") == ""
