{
    "name": "Runbot Test Runner (Project Task)",
    "summary": "Convert reproduction steps to JSON via AI and replay bug scenarios on Runbot",
    "version": "1.1.0",  # Odoo prefixes the series (17.0 / 18.0 / 19.0) automatically
    "category": "Services/Project",
    "author": "Your Company",
    "license": "LGPL-3",
    "depends": ["project"],
    "data": [
        "security/ir.model.access.csv",
        "views/runbot_target_views.xml",
        "views/res_config_settings_views.xml",
        "views/project_task_views.xml",
    ],
    "installable": True,
    "application": False,
}
