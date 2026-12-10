# pg_dump must match the server's major version, so this starts from the same image as the db service.
FROM postgres:18.6

RUN apt-get update \
    && apt-get install -y --no-install-recommends awscli ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY backup.sh verify-restore.sh /usr/local/bin/
RUN chmod 0755 /usr/local/bin/backup.sh /usr/local/bin/verify-restore.sh \
    && mkdir -p /backups && chown postgres:postgres /backups

USER postgres
VOLUME /backups
ENTRYPOINT ["/usr/local/bin/backup.sh"]
CMD ["loop"]
