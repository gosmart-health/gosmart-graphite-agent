"""Server-rendered Jinja2 web routes and static assets for GoSmart Graphite Agent."""

from gosmart_graphite_agent.web.router import STATIC_DIR, TEMPLATES_DIR, web_router

__all__ = ["STATIC_DIR", "TEMPLATES_DIR", "web_router"]
