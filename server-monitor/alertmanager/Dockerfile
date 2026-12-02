FROM prom/alertmanager:v0.28.1
COPY alertmanager.tmpl.yml telegram.tmpl /etc/alertmanager/
COPY --chmod=755 entrypoint.sh /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
