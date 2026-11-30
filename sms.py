"""Sending the visitor OTP by SMS.
Production: set GES_SMS_PROVIDER=twilio with TWILIO_SID, TWILIO_TOKEN, TWILIO_FROM (an Indian gateway such as MSG91
can be added in send_sms in the same way). Without a provider the app runs in DEMO MODE: the OTP is written to the
terminal / instance/sms_outbox.log and shown on the receptionist's screen so the flow can be tested."""
import base64, json, os, urllib.parse, urllib.request


def configured():
    return os.environ.get("GES_SMS_PROVIDER", "").lower() == "twilio" and all(
        os.environ.get(k) for k in ("TWILIO_SID", "TWILIO_TOKEN", "TWILIO_FROM"))


def demo_mode():
    return not configured()


def send_sms(mobile10, text, instance_dir):
    """Returns (ok, error_message)."""
    if demo_mode():
        with open(os.path.join(instance_dir, "sms_outbox.log"), "a", encoding="utf-8") as f:
            f.write(f"To +91{mobile10}: {text}\n")
        print(f"\n[DEMO SMS] To +91{mobile10}: {text}\n")
        return True, None
    sid, token = os.environ["TWILIO_SID"], os.environ["TWILIO_TOKEN"]
    body = urllib.parse.urlencode({"To": "+91" + mobile10, "From": os.environ["TWILIO_FROM"], "Body": text}).encode()
    req = urllib.request.Request(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json", data=body)
    req.add_header("Authorization", "Basic " + base64.b64encode(f"{sid}:{token}".encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return (200 <= r.status < 300), None
    except Exception as exc:
        return False, f"SMS could not be sent ({exc.__class__.__name__}). Please try again."
