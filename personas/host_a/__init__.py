from pathlib import Path
SYSTEM_PROMPT=Path(__file__).with_name("ja.md").read_text("utf-8")
TURN_GUIDANCE='気付いた点や自然な感想を短く伝える。'
