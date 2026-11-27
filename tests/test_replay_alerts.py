import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import replay_alerts  # noqa: E402


def test_replay_counts_old_and_new(tmp_path):
    lines = []
    for i in range(120):  # 10 分钟持续头前倾，每 5s 一帧
        lines.append(json.dumps({"ts": f"2026-11-27T10:{i * 5 // 60:02d}:{i * 5 % 60:02d}",
                                 "event": "bad", "neck": 40.0, "shoulder": 1.0, "shoulder_dir": 1,
                                 "head_tilt": 1.0, "head_tilt_dir": 1, "torso": None}))
    (tmp_path / "posture.jsonl").write_text("\n".join(lines))
    frames = replay_alerts.load_frames(str(tmp_path))
    days, _ = replay_alerts.replay(frames, replay_alerts.STAGE_TABLE[1], 15, 15)
    c = days["2026-11-27"]
    assert c["old_alerts"] > 20          # 旧规则每 15s 一条
    assert c["new_notify"] + c["new_nudge"] <= 4
    assert c["new_ignored"] >= 1
