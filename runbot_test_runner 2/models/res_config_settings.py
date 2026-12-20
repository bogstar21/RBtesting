# -*- coding: utf-8 -*-
"""Global configuration for Runbot Test Runner AI & security options."""
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    runbot_ai_provider = fields.Selection(
        [
            ("openai", "OpenAI"),
            ("gemini", "Google Gemini"),
            ("anthropic", "Anthropic Claude"),
            ("openai_compatible", "OpenAI-Compatible Endpoint"),
        ],
        string="AI service",
        default="openai",
        config_parameter="runbot_test_runner.ai_provider",
    )
    runbot_ai_api_key = fields.Char(
        string="API key",
        config_parameter="runbot_test_runner.ai_api_key",
        groups="project.group_project_manager",
    )
    runbot_ai_model = fields.Char(
        string="Model",
        config_parameter="runbot_test_runner.ai_model",
        help="Optional. Leave blank to use provider default (gpt-4o-mini, gemini-2.5-flash, claude-sonnet-4-20250514).",
    )
    runbot_ai_base_url = fields.Char(
        string="Custom endpoint address",
        config_parameter="runbot_test_runner.ai_base_url",
        help="Optional custom endpoint (used for OpenAI-compatible servers like OpenRouter, Groq, or Ollama).",
    )
    runbot_allow_private_hosts = fields.Boolean(
        string="Allow test environments on private networks",
        config_parameter="runbot_test_runner.allow_private_hosts",
        help="Advanced: lets tests connect to localhost or internal servers. Leave off for Runbot.",
    )
