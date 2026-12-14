"""Integration checks for directory links, native picker and isolated file copies."""

import os
from pathlib import Path
import subprocess
from uuid import uuid4

import pytest

from researchpilot.api import local_projects
from researchpilot.execution.files import MAX_BYTES, WorkspaceFiles
from researchpilot.tools.dispatcher import ToolError
from test_api import client, start, wait


@pytest.fixture
def area():
    root = (
        Path(__file__).resolve().parents[1]
        / ".local"
        / "test-local-projects"
        / uuid4().hex
    )
    root.mkdir(parents=True)
    return root


def attach(c, path):
    return c.post("/api/projects/import", json={"path": str(path)})


def test_native_directory_picker_token_cancel_error_and_no_implicit_access(
    area, monkeypatch
):
    seen = []

    def open_picker(args, **kw):
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, stdout='"E:/\\u9879\\u76ee"')

    monkeypatch.setattr(local_projects.subprocess, "run", open_picker)
    with client(area / "home") as c:
        assert (
            c.post("/api/projects/browse", headers={"x-rp-token": "bad"}).status_code
            == 403
        )
        assert not seen
        assert c.post("/api/projects/browse").json() == {"path": "E:/项目"}
        assert "-I" in seen[0] and "-c" in seen[0]
        assert len(c.get("/api/bootstrap").json()["projects"]) == 1
        monkeypatch.setattr(local_projects, "_pick_directory", lambda: "")
        assert c.post("/api/projects/browse").json() == {"path": ""}

        def failed():
            raise subprocess.TimeoutExpired("picker", 90)

        monkeypatch.setattr(local_projects, "_pick_directory", failed)
        r = c.post("/api/projects/browse")
        assert r.status_code == 503 and "路径" in r.json()["detail"]


def test_attach_is_live_reusable_and_reopened(area):
    project = area / "本机 项目"
    project.mkdir()
    source = project / "README.md"
    source.write_text("初始版本", encoding="utf-8")
    home = area / "home"
    with client(home) as c:
        r = attach(c, project)
        assert r.is_success, r.text
        p = r.json()
        assert p["local"] and p["name"] == project.name
        assert Path(p["root"]) == project
        assert list(project.iterdir()) == [source]
        assert attach(c, project.as_posix() + "/").json()["id"] == p["id"]
        assert len(c.get("/api/bootstrap").json()["projects"]) == 2
        path = f"/api/projects/{p['id']}"
        s = c.post(path + "/sessions", json={"name": "real"}).json()
        run = wait(c, start(c, s["id"], "列出工作区文件"))
        assert run["verified"] and run["answer"] == "README.md"
    source.write_text("停机修改", encoding="utf-8")
    (project / "sales.csv").write_text(
        "date,region,amount\n01,北,21.10\n", encoding="utf-8"
    )
    with client(home) as c:
        assert attach(c, project).json()["id"] == p["id"]
        assert c.get(path + "/state").json()["changes"] == ["README.md", "sales.csv"]
        url = start(c, s["id"], "分析 sales.csv 并生成报告")
        pending = wait(c, url)
        assert not (project / "report.md").exists()
        c.post(url + "/approve", json={"id": pending["approval"]["id"], "allow": True})
        assert wait(c, url)["verified"]
        assert "21.10" in (project / "report.md").read_text(encoding="utf-8")
        assert source.read_text(encoding="utf-8") == "停机修改"


def test_missing_directory_and_replaced_directory_fail_closed(area):
    # Simulate offline and replaced drives without modifying the original files.
    from researchpilot.storage import Store

    home = area / "data"
    project = area / "workspace"
    project.mkdir()
    with client(home) as c:
        p = attach(c, project).json()
    store = Store(home / "pilot.sqlite3")
    path = f"/api/projects/{p['id']}/state"
    with client(home) as c:
        store.put("projects", p["id"], dict(p, root=str(area / "disconnected")))
        assert c.get(path).status_code == 409
        store.put("projects", p["id"], p)
        assert c.get(path).is_success
        other = area / "other"
        other.mkdir()
        store.put("projects", p["id"], dict(p, root=str(other)))
        assert c.get(path).status_code == 409
        assert attach(c, other).json()["id"] != p["id"]


def test_forbid_invalid_paths_sensitive_roots_links_and_overlap(area):
    home = area / "appdata"
    outside = area / "external"
    outside.mkdir()
    link = area / "junction"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    (outside / "nested").mkdir()
    (outside / ".ssh").mkdir()
    (outside / "entry.txt").write_text("not a directory")
    with client(home) as c:
        for path in [
            "relative",
            "",
            area.anchor,
            Path.home(),
            area,
            home,
            home / "projects",
            r"\\example.invalid\share",
            "//example.invalid/folder",
            area / "missing",
            link,
            link / "nested",
            outside / ".ssh",
            outside / "entry.txt",
            outside / "nested" / "..",
        ]:
            assert attach(c, path).status_code in (403, 422), path
        assert len(c.get("/api/bootstrap").json()["projects"]) == 1


@pytest.mark.parametrize("folder", ["src", "tests", "scripts"])
def test_project_code_is_readable_but_never_overwritten(area, folder):
    files = WorkspaceFiles(area)
    (area / folder).mkdir()
    path = folder + "/a.py"
    (area / path).write_text("pass")
    assert files.read(path) == "pass"
    assert files.list(folder) == ["a.py"]
    with pytest.raises(ToolError):
        files.write(path, "new")
    with pytest.raises(ToolError):
        files.write(folder + "/new.py", "new")
    assert files.read(path) == "pass"


def upload(c, files):
    return c.post(
        "/api/projects/files",
        json={"name": "文本副本", "files": [dict(name=n, content=t) for n, t in files]},
    )


def test_copy_does_not_modify_content_or_seed_extra_files(area):
    with client(area / "home") as c:
        files = [("说明.md", "  行一\r\n尾行  \n"), ("empty.txt", "")]
        r = upload(c, files)
        assert r.is_success, r.text
        project = r.json()
        root = Path(project["root"])
        assert root.parent == area / "home" / "projects"
        assert not project.get("local")
        assert {f.name: f.read_bytes().decode("utf8") for f in root.iterdir()} == dict(
            files
        )
        assert upload(c, files).json()["id"] != project["id"]
        assert "行一" not in c.get("/api/bootstrap").text


def test_validate_every_file_before_writing_or_registering(area):
    home = area / "home"
    with client(home) as c:
        before = list((home / "projects").iterdir())
        invalid = [
            "../x",
            "C:/x",
            "a/b",
            r"a\b",
            "a:alt",
            ".env",
            "auth.json",
            "private-key.md",
            "id_rsa.txt",
            "api-key.json",
            "passwd",
            "legacy.sqlite",
            "data.pdf",
            "c" * 28 + ".txt",
            "a.key",
            "secret.dat",
            "a.TxT",
            "foo.",
            "NUL",
            "",
        ]
        for name in invalid:
            response = upload(
                c, [("a.txt", "body-not-returned"), (name, "should-not-be-written")]
            )
            assert response.status_code == 422, name
            assert "body-not-returned" not in response.text
        assert upload(c, [("a", "a\x00b")]).status_code == 422
        assert upload(c, []).status_code == 422
        assert upload(c, [(str(i), "a") for i in range(33)]).status_code == 422
        assert upload(c, [("a", "三" * (MAX_BYTES // 3 + 1))]).status_code == 413
        assert (
            upload(c, [(str(i), "a" * MAX_BYTES) for i in range(9)]).status_code == 413
        )
        assert list((home / "projects").iterdir()) == before
        assert len(c.get("/api/bootstrap").json()["projects"]) == 1
