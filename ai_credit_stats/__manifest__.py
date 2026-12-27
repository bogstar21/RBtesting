{
    "name": "AI Credits Stats & Systray Widget",
    "version": "18.0.1.0.0",
    "category": "Productivity/AI",
    "summary": "Monitoriza el consumo estimado de créditos de IA y el saldo restante desde el systray.",
    "author": "Bohdan Starchenko",
    "license": "LGPL-3",
    "depends": ["base", "web", "base_setup"],
    "data": [
        "security/ir.model.access.csv",
        "data/ai_credit_cost_data.xml",
        "views/ai_credit_cost_views.xml",
        "views/ai_credit_usage_views.xml",
        "views/res_config_settings_views.xml",
        "views/ai_credit_menus.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "ai_credit_stats/static/src/components/ai_credit_systray/ai_credit_systray.scss",
            "ai_credit_stats/static/src/components/ai_credit_systray/ai_credit_systray.js",
            "ai_credit_stats/static/src/components/ai_credit_systray/ai_credit_systray.xml",
        ],
    },
    "installable": True,
    "application": True,
}
