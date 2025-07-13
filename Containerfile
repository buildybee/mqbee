FROM vernemq/vernemq:latest
USER root
COPY vernemq.conf /vernemq/etc/vernemq.conf
RUN chmod 666 /vernemq/etc/vernemq.conf && chown vernemq:vernemq /vernemq/etc/vernemq.conf
USER vernemq