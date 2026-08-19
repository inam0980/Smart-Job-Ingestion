# PythonAnywhere WSGI configuration
# ---------------------------------
# Copy the contents of this file into the WSGI file that PythonAnywhere shows
# on the Web tab (it lives at /var/www/<username>_pythonanywhere_com_wsgi.py).
#
# Two things differ from the auto-generated template:
#   1. the settings module is `smart_job_ingestion.settings`, not `pb.settings`
#   2. this project reads its configuration from a .env file, which is NOT in
#      git, so it must be created on the server (see README section 15b)

import os
import sys

# The directory that contains manage.py. Change the username/folder to match
# where you actually cloned the repository.
project_home = "/home/inamscraping/pb/Smart-Job-Ingestion"
if project_home not in sys.path:
    sys.path.insert(0, project_home)

os.environ["DJANGO_SETTINGS_MODULE"] = "smart_job_ingestion.settings"

# settings.py calls load_dotenv(BASE_DIR / ".env"), so creating that file on the
# server is enough. If you would rather not keep a .env there, delete the file
# and uncomment these instead — but never commit real values to git.
#
# os.environ["SECRET_KEY"] = "paste-a-generated-50-char-key-here"
# os.environ["DEBUG"] = "False"
# os.environ["ALLOWED_HOSTS"] = "inamscraping.pythonanywhere.com"

# --- Free-account outbound internet -----------------------------------------
# PythonAnywhere free accounts may only reach hosts on their allowlist, and only
# through this proxy. requests picks these up automatically (trust_env is on).
# Keep both lines on a free account; a paid account needs neither.
os.environ["http_proxy"] = "http://proxy.server:3128"
os.environ["https_proxy"] = "http://proxy.server:3128"

# arbeitnow.com is NOT on that allowlist, but boards-api.greenhouse.io and
# remotive.com are. The chain below therefore starts with a source this host can
# actually reach, so the deployed demo shows a primary success rather than a
# permanent fallback. Remove this line to use the default order
# (arbeitnow, greenhouse, remotive) on a host with unrestricted internet.
os.environ.setdefault("INGESTION_SOURCES", "greenhouse,remotive,arbeitnow")

from django.core.wsgi import get_wsgi_application  # noqa: E402  (must follow the env setup)

application = get_wsgi_application()
