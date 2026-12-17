# Standard Odoo 19 Community + one custom addon (runbot_test_runner).
# Railway builds this file directly; Postgres comes from Railway's Postgres service.
FROM odoo:19.0

USER root
COPY --chown=odoo:odoo ./runbot_test_runner /mnt/extra-addons/runbot_test_runner
COPY --chown=odoo:odoo ./start.sh /start.sh
RUN chmod +x /start.sh
USER odoo

ENTRYPOINT ["/start.sh"]
