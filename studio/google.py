"""Short-lived Google access tokens, and errors that say why one was refused."""
import re
import subprocess

EMAIL = re.compile(r'[\w.+%-]+@[\w.-]+')
# Tokens, keys, signatures and resource names are long unbroken runs. Dots stay out of
# the run so a host name such as oauth2.googleapis.com survives, and it is what a reader needs.
LONG_RUN = re.compile(r'[\w+/=~%-]{20,}')
# Google project numbers and account ids.
LONG_NUMBER = re.compile(r'\d{6,}')
MESSAGE_LINES = 8
MESSAGE_CHARACTERS = 1000


class AccessTokenError(ValueError):
    """gcloud did not return an access token."""


def redact(text):
    """Remove everything from gcloud's message that could be a credential or name an account."""
    for pattern in (EMAIL, LONG_RUN, LONG_NUMBER):
        text = pattern.sub('[hidden]', text)
    return text


def access_token(scope):
    """Return a token for one Google API scope, or raise with gcloud's own reason, redacted."""
    result = subprocess.run(
        ['gcloud', 'auth', 'print-access-token', f'--scopes=https://www.googleapis.com/auth/{scope}'],
        capture_output=True, text=True)
    if result.returncode:
        # Only stderr is reported: stdout is where gcloud prints the token.
        lines = [line.strip() for line in redact(result.stderr or '').splitlines() if line.strip()]
        reason = '\n'.join(lines[-MESSAGE_LINES:])[-MESSAGE_CHARACTERS:] or 'gcloud gave no reason'
        raise AccessTokenError(f'gcloud could not get a Google access token for {scope} '
                               f'(exit status {result.returncode}):\n{reason}')
    return result.stdout.strip()
