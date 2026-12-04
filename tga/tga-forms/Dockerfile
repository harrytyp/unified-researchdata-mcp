FROM python:3.12-slim
WORKDIR /app
# requests: eLabFTW export, msgpack: entry archives, matplotlib: the DTG figure
# in the ELN package - all three are needed by the pages and the export.
# pymongo: the admin page creates operator access tokens directly in the
# NOMAD database (NOMAD 1.4.2 has no page and its route only mints for the
# caller). Pure-python driver, no build tools needed.
RUN pip install --no-cache-dir nicegui==2.* requests msgpack matplotlib pymongo
COPY app.py nomad_api.py style_css.py session_email.py ui_notify.py templates.py tokens.py segments_check.py operator_login.py access.py roles.py ./
# Die Tests liegen mit im Image, damit sie auf dem Server direkt
# laufen koennen (test_units und e2e_units brauchen nur die stdlib).
COPY test_units.py e2e_units.py test_templates.py test_tokens.py check_operator_login.py check_access.py check_dropoff.py check_roles.py ./
COPY notify ./notify
ENV PORT=8090 \
    NOMAD_API_INTERNAL=http://app:8000/nomad-oasis/api/v1 \
    TGA_CONFIG_DIR=/data \
    TGA_MONGO_URL=mongodb://mongo:27017 \
    TGA_MONGO_DB=nomad_oasis_v1
EXPOSE 8090
CMD ["python", "app.py"]
