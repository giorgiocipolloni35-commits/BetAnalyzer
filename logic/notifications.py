import os
import requests
import logging

logger = logging.getLogger(__name__)

class EmailService:
    def __init__(self):
        self.resend_key = os.getenv("RESEND_API_KEY")
        self.brevo_key = os.getenv("BREVO_API_KEY")
        # Per Resend, se non hai un dominio verificato, usa alerts@resend.dev
        self.from_email = os.getenv("EMAIL_FROM", "BetAnalyzer <onboarding@resend.dev>")

    def send(self, to_email, subject, html):
        """Invia un'email già composta (vedi logic/match_report.py)."""
        if self.resend_key:
            return self._send_via_resend(to_email, subject, html)
        elif self.brevo_key:
            return self._send_via_brevo(to_email, subject, html)
        else:
            logger.error("Email fallita: Nessuna API KEY configurata nel file .env")
            return False

    def _send_via_resend(self, to, subject, html):
        url = "https://api.resend.com/emails"
        headers = {
            "Authorization": f"Bearer {self.resend_key}",
            "Content-Type": "application/json"
        }
        data = {
            "from": self.from_email,
            "to": [to],
            "subject": subject,
            "html": html
        }
        try:
            resp = requests.post(url, json=data, headers=headers)
            if resp.status_code in [200, 201, 202]:
                logger.info(f"Email Resend inviata con successo a {to}")
                return True
            else:
                logger.error(f"Errore Resend API ({resp.status_code}): {resp.text}")
                return False
        except Exception as e:
            logger.error(f"Eccezione invio Resend: {e}")
            return False

    def _send_via_brevo(self, to, subject, html):
        url = "https://api.brevo.com/v3/smtp/email"
        headers = {
            "api-key": self.brevo_key,
            "Content-Type": "application/json"
        }
        data = {
            "sender": {"name": "BetAnalyzer", "email": "alerts@betanalyzer.pro"},
            "to": [{"email": to}],
            "subject": subject,
            "htmlContent": html
        }
        try:
            resp = requests.post(url, json=data, headers=headers)
            if resp.status_code in [200, 201, 202]:
                logger.info(f"Email Brevo inviata con successo a {to}")
                return True
            else:
                logger.error(f"Errore Brevo API ({resp.status_code}): {resp.text}")
                return False
        except Exception as e:
            logger.error(f"Eccezione invio Brevo: {e}")
            return False
