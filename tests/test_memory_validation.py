"""Exercise the scoped management API without a browser or live server."""

import pytest

from test_api import client, session


def test_memory_changes_are_bound_to_project_session_and_scope(tmp_path):
    with client(tmp_path) as c:
        pid = c.get("/api/bootstrap").json()["projects"][0]["id"]
        other = c.post("/api/projects", json={"name": "other"}).json()["id"]
        here = f"/api/projects/{pid}/memory"
        there = f"/api/projects/{other}/memory"
        sid, sibling = session(c), session(c)
        data = dict(session_id=sid, scope="session", kind="working", content="draft")
        item = c.post(here, json=data).json()
        update = dict(data, id=item["id"], content="edited")

        assert c.post(there, json=update).status_code == 404
        assert c.get(there, params={"session_id": sid}).status_code == 404
        assert c.post(here, json=dict(update, session_id=sibling)).status_code == 422
        assert c.post(here, json=dict(update, scope="global")).status_code == 422
        assert c.post(here, json=dict(data, session_id="")).status_code == 422
        path = f"{here}/{item['id']}"
        for wrong in ("", sibling):
            assert c.delete(path, params={"session_id": wrong}).status_code == 404
            assert c.get(here, params={"session_id": wrong}).json() == []

        assert c.get(here, params={"session_id": sid}).json() == [item]
        assert c.post(here, json=update).json()["content"] == "edited"
        assert c.post("/api/memory", json={"enabled": False}).is_success
        assert c.delete(path, params={"session_id": sid}).status_code == 403
        assert c.post("/api/memory", json={"enabled": True}).is_success
        assert c.delete(path, params={"session_id": sid}).is_success
        assert c.get(here, params={"session_id": sid}).json() == []

        shared = c.post(here, json=dict(data, session_id="", scope="global")).json()
        assert c.get(there).json() == [shared]


def test_skill_actions_and_selection_are_project_specific(tmp_path):
    from researchpilot.skills import Skills
    from researchpilot.storage import Store

    with client(tmp_path) as c:
        project = c.get("/api/bootstrap").json()["projects"][0]
        other = c.post("/api/projects", json={"name": "other"}).json()["id"]
        key = "builtin:report"
        path = f"/api/projects/{project['id']}/skills/{key}"
        assert c.post(path, json={"action": "rollback"}).status_code == 422
        assert c.post(path, json={"action": "enable"}).json()["enabled"] is True
        rows = c.get(f"/api/projects/{other}/skills").json()
        assert not next(row for row in rows if row["id"] == key)["enabled"]
        store = Store(tmp_path / "pilot.sqlite3")
        skills = Skills(tmp_path, project["root"], store, project["id"])
        for invalid in ([key, key], [""], [None], "", None):
            with pytest.raises(ValueError):
                skills.select("sales.csv", invalid)
        assert [s["id"] for s in skills.select("sales.csv", [key])] == [key]


@pytest.mark.parametrize("change", ["unreadable", "revised"])
def test_skill_changed_during_enable_is_not_approved(tmp_path, monkeypatch, change):
    from researchpilot.skills import _files

    folder = tmp_path / "skills" / "format"
    folder.mkdir(parents=True)
    skill = folder / "SKILL.md"
    text = "---\nname: format\ndescription: format\n---\nOriginal"
    skill.write_text(text, encoding="utf-8")
    original = _files.read

    def changed_read(path, limit, *, prefix=False):
        if not prefix:
            if change == "unreadable":
                raise OSError("Skill unavailable")
            skill.write_text(text + " revised", encoding="utf-8")
        return original(path, limit, prefix=prefix)

    with client(tmp_path) as c:
        pid = c.get("/api/bootstrap").json()["projects"][0]["id"]
        path = f"/api/projects/{pid}/skills"
        with monkeypatch.context() as patch:
            patch.setattr(_files, "read", changed_read)
            response = c.post(path + "/global:format", json={"action": "enable"})
            assert response.status_code == 422
        rows = c.get(path).json()
        assert not next(row for row in rows if row["id"] == "global:format")["enabled"]
        response = c.post(path + "/global:format", json={"action": "enable"})
        assert response.json()["enabled"] is True
