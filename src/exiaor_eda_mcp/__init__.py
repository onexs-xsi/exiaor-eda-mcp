"""EXIAOR EDA's Python service and engineering algorithms for JLCEDA Pro."""
from importlib.metadata import version

__version__ = version('exiaor-eda-mcp')

# Distribution name, MCP server ID and Windows bundle share one spelling.
APP_ID = 'exiaor-eda-mcp'
GUI_EXE = f'{APP_ID}.exe'
CLI_EXE = f'{APP_ID}-cli.exe'

BRAND = 'EXIAOR'
PRODUCT = f'{BRAND} EDA'
WORKBENCH_TITLE = f'{PRODUCT} 工作台'
BYLINE = 'by onexs'
WORKBENCH_CAPTION = f'{WORKBENCH_TITLE} · {BYLINE}'
MCP_TITLE = f'{PRODUCT} MCP'
