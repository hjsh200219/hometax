from pathlib import Path


def test_read_workflow_does_not_force_fresh_login():
    skill = (Path(__file__).parents[1] / "skills/hometax/SKILL.md").read_text(encoding="utf-8")
    workflow = skill.split("## 조회 순서", 1)[1].split("## 조회 명령", 1)[0]
    assert "hometax login" not in workflow
    assert "세션" in workflow
    assert "UPSTREAM_THROTTLED" in workflow
    assert "원인 미확정" in workflow
    assert "UPSTREAM_RESPONSE_CHANGED" in workflow
    assert "인증된 사용자" in workflow
