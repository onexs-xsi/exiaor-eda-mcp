"""Declarative MCP tool registrar tracking domain and feature ownership."""
from __future__ import annotations

from typing import Any, Callable

from .tool_directory import DOMAINS


class ToolRegistrar:
    """Wraps MCPServer.tool() so every module declares its tool domain and optional feature."""

    def __init__(self, server: Any):
        self.server = server
        if not hasattr(server, '_tool_domains'):
            server._tool_domains = {}
        if not hasattr(server, '_tool_features'):
            server._tool_features = {}

    def tool(
        self,
        *,
        domain: str,
        feature: str | None = None,
        annotations: Any = None,
        structured_output: bool | None = None,
        **kwargs: Any,
    ) -> Callable:
        if domain not in DOMAINS:
            raise ValueError(f'Unknown MCP tool domain: {domain}')
        decorator_kwargs = dict(kwargs)
        if annotations is not None:
            decorator_kwargs['annotations'] = annotations
        if structured_output is not None:
            decorator_kwargs['structured_output'] = structured_output
        inner = self.server.tool(**decorator_kwargs)

        def register(fn: Callable) -> Callable:
            wrapped = inner(fn)
            tool_name = decorator_kwargs.get('name') or fn.__name__
            if tool_name in self.server._tool_domains:
                raise ValueError(f'Duplicate MCP tool registration: {tool_name}')
            self.server._tool_domains[tool_name] = domain
            if feature:
                self.server._tool_features[tool_name] = feature
            return wrapped

        return register
