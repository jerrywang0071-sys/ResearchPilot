from test_api import client


def test_open_connected_source_files_without_sending_a_task(tmp_path):
    project = tmp_path / "source"
    (project / "src").mkdir(parents=True)
    (project / "src" / "App.vue").write_text("你好 Vue", encoding="utf-8")
    (project / "Dockerfile").write_text("FROM scratch")
    (project / "asset.bin").write_bytes(b"\x00\xfa")
    (project / "auth.json").write_text("secret")
    with client(tmp_path / "workbench") as c:
        attached = c.post("/api/projects/import", json={"path": str(project)}).json()
        url = "/api/projects/" + attached["id"]
        state = c.get(url + "/state").json()
        assert set(state["files"]) == {"src/App.vue", "Dockerfile"}

        def read(path):
            return c.get(url + "/preview", params={"path": path})

        assert read("src/App.vue").json()["content"] == "你好 Vue"
        (project / "src" / "App.vue").write_text("changed")
        assert read("src/App.vue").json()["content"] == "changed"
        for path in (
            "auth.json",
            "../workbench/pilot.sqlite3",
            "asset.bin",
            "missing.md",
        ):
            assert read(path).status_code in {403, 404, 422}
        assert c.get("/api/stats").json()["runs"] == 0
