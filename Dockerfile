FROM python:3.12-alpine
WORKDIR /app
COPY server.py ./
COPY static ./static
EXPOSE 8025
VOLUME ["/data"]
ENV DB_PATH=/data/mail.db
CMD ["python3", "server.py"]
