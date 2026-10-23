import os
import tempfile

# Configure the app before it is imported by any test module.
_tmp = tempfile.mkdtemp(prefix="udfgen-test-")
os.environ.update(
    SECRET_KEY="test-secret-key-test-secret-key-test-secret",
    DATA_DIR=_tmp,
    COOKIE_SECURE="false",
    ANON_RATE_LIMIT="3/hour",
    LOGIN_RATE_LIMIT="5/15minute",
    REGISTER_RATE_LIMIT="50/hour",
    MAX_UPLOAD_MB="1",
    TIERS_JSON='{"standart": {"label": "Standart", "limits": "4/hour"}, "sinirsiz": {"label": "Sınırsız", "limits": ""}}',
)
