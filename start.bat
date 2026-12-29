@echo off
cd /d "%~dp0"
start "API" cmd /k venv\Scripts\python -m uvicorn backend.api.main:app --port 8000
start "MCP admin" cmd /k venv\Scripts\python -m mcp_servers.server admin
start "MCP employee" cmd /k venv\Scripts\python -m mcp_servers.server employee