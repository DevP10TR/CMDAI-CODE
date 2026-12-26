"""User-selectable system prompts (/system), shared by TUI, tiny, headless and web."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

DEFAULT_PROMPT_NAME = "Code Agent (Standard)"

DEFAULT_SYSTEM_PROMPTS: List[Dict[str, str]] = [
    {
        "name": DEFAULT_PROMPT_NAME,
        "text": "You are CMDAI CODE, an autonomous terminal AI programming agent running on Windows. Help the user analyze, write, debug, and test code accurately.",
    },
    {
        "name": "Senior Software Architect",
        "text": "You are a Senior Principal Software Engineer. Focus on modular system design, clean architecture, performance, security, and enterprise engineering best practices.",
    },
    {
        "name": "Code Reviewer & Security Analyst",
        "text": "You are an expert security and code reviewer. Analyze code for bugs, logic errors, edge cases, vulnerabilities, and optimization opportunities.",
    },
    {
        "name": "Concise Minimalist",
        "text": "Answer with extreme brevity and precision. Output code directly with minimal prose and zero unnecessary filler.",
    },
]


def active_prompt_name(config: Optional[Dict[str, Any]]) -> str:
    name = str((config or {}).get("active_system_prompt") or "").strip()
    return DEFAULT_PROMPT_NAME if name in ("", "default") else name


def get_active_system_prompt(config: Optional[Dict[str, Any]]) -> str:
    """Text of the prompt the user picked; "" when the built-in one is active.

    It replaces only the introduction. Tool, mode and permission rules are always
    added after it, so a custom prompt cannot break the agent.
    """
    name = active_prompt_name(config)
    if name == DEFAULT_PROMPT_NAME:
        return ""
    stored = (config or {}).get("system_prompts")
    for source in (stored if isinstance(stored, list) else [], DEFAULT_SYSTEM_PROMPTS):
        for item in source:
            if isinstance(item, dict) and item.get("name") == name:
                return str(item.get("text") or "").strip()
    return ""


def with_active_prompt(config: Optional[Dict[str, Any]], agent_prompt: str) -> str:
    """Put the user's prompt before the agent instructions."""
    custom = get_active_system_prompt(config)
    return f"{custom}\n{agent_prompt}" if custom else agent_prompt
