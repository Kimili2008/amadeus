"""v0.8 plugins: data-only character packages (spec v0.8.2 Part B). See loader.py."""

from core.plugins.loader import (LINE_KEYS, PluginError, PluginManager, PluginManifest, PluginPersona, default_persona,
                                 load_plugin, validate_plugin_dir)  # fmt: skip

__all__ = ["LINE_KEYS", "PluginError", "PluginManager", "PluginManifest", "PluginPersona", "default_persona",
           "load_plugin", "validate_plugin_dir"]
