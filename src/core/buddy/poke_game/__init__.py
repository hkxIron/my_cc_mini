"""Idle Adventure (IA) — buddy world exploration roguelike.

Entry point for /buddy ia command.

本模块是 Poke Game（Idle Adventure）的入口包。
通过导入 start_game 函数，外部可以直接启动游戏主循环。
"""
from __future__ import annotations

from .loop import start_game

__all__ = ["start_game"]
