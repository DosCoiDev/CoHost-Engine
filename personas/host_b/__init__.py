from pathlib import Path
SYSTEM_PROMPT=Path(__file__).with_name("ja.md").read_text("utf-8")
TURN_GUIDANCE='別の視点から短く感想や分析、軽いツッコミを返す。'
