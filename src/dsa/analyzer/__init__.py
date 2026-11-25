"""Analyzer package: text/frame -> structured Detections."""
from dsa.analyzer.base import Analyzer
from dsa.analyzer.rule_analyzer import AnalyzerConfigError, RuleBasedAnalyzer

__all__ = ["Analyzer", "AnalyzerConfigError", "RuleBasedAnalyzer"]
