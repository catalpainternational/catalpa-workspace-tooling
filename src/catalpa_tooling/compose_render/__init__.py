"""Rendered compose hosts (tooling 2.0, M7; docs/M7_COMPOSE_RENDER.md).

An env opts in with ``render: true`` in its ``info.yaml``. Its host-side files are then
committed under ``docker/envs/<env>/generated/compose/`` and compared with ``dk <env> check``.
Slice 1 renders the storage section only; nothing is written to a host yet.
"""
