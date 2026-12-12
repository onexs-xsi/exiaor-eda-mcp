"""EXIAOR EDA's Python service and engineering algorithms for JLCEDA Pro."""
from importlib.metadata import version

__version__ = version('exiaor-eda-mcp')

# Display names only. Upgrade paths, pairing keys and tool IDs are persisted separately.
BRAND = 'EXIAOR'
PRODUCT = f'{BRAND} EDA'
WORKBENCH_TITLE = f'{PRODUCT} 工作台'
BYLINE = 'by onexs'
WORKBENCH_CAPTION = f'{WORKBENCH_TITLE} · {BYLINE}'
MCP_TITLE = f'{PRODUCT} MCP'
LINK_TITLE = f'{PRODUCT} Link'
