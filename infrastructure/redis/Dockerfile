FROM redis:7.4.2-alpine
RUN mkdir -p /usr/local/etc/redis
COPY --chmod=644 none.conf rdb.conf aof_everysec.conf aof_always.conf /usr/local/etc/redis/
