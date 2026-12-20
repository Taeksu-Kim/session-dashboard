"""session_dashboard — 여러 Claude Code 세션을 한 화면에서 보고, 세션이 묻는 것을 카드로 받아 답한다 (옛 이름 ask_panel)."""
from .app import create_app
from .service import Service

__all__ = ["create_app", "Service"]
