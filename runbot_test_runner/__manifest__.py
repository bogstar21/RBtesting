{
    "name": "Runbot Test Runner (Project Task)",
    "summary": "Describe a bug in plain words; AI reproduces it on a test Odoo (e.g. Runbot) and reports the result",
    "version": "1.3.0",  # Odoo prefixes the series (17.0 / 18.0 / 19.0) automatically
    "category": "Services/Project",
    "author": "Your Company",
    "license": "LGPL-3",
    "depends": ["project"],
    "data": [
        "security/ir.model.access.csv",
        "views/runbot_target_views.xml",
        "views/res_config_settings_views.xml",
        "views/project_task_views.xml",
        "data/remove_old_sync_cron.xml",
    ],
    "installable": True,
    "application": False,
}
