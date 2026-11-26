"""Agent package (Part 8): offline-by-default Q&A/summary layer over
tools.py's thin FrameIndex/EntityTracker/AlertEngine wrappers, with an
online LangChain+ChatAnthropic path when ANTHROPIC_API_KEY is set.
"""
from dsa.agent.agent import Agent, AgentResponse
from dsa.agent.config import AgentConfigError

__all__ = ["Agent", "AgentResponse", "AgentConfigError"]
