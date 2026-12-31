FROM node:24-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202
WORKDIR /opt/reader
COPY --chown=node:node origins.mjs reader.mjs regions.mjs workers.mjs ./
USER node
ENV REGION_BIND=0.0.0.0
EXPOSE 18085
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:'+(process.env.REGION_PORT||18085)+'/health/ready').then(r=>process.exit(r.ok?0:1),()=>process.exit(1))"]
ENTRYPOINT ["node", "reader.mjs"]
CMD ["/config/sources.csv"]
