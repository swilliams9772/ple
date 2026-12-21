"""E-mail (.eml, RFC 5322/MIME) reading and writing, stdlib only.

text(data) -> headers, plain-text body (HTML converted) and attachment list.
write(path, sender, to, subject, body, cc=None, attachments=None, in_reply_to=None, date=None)
builds a valid message, optionally as a reply (In-Reply-To/References).
"""

import email
import email.policy
import email.utils
import html
import mimetypes
import os
import re
from email.message import EmailMessage


def _html_text(h):
    h = re.sub(r"(?is)<(script|style).*?</\1>", "", h)
    h = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", h)
    h = re.sub(r"(?i)</t[dh]>", " | ", h)
    return html.unescape(re.sub(r"<[^>]+>", "", h))


def parse(data):
    if isinstance(data, str):
        data = data.encode("utf-8", "replace")
    return email.message_from_bytes(data, policy=email.policy.default)


def text(data, max_body=200000):
    msg = parse(data)
    out = []
    for h in ("From", "To", "Cc", "Date", "Subject", "Message-ID", "In-Reply-To"):
        if msg[h]:
            out.append("%s: %s" % (h, msg[h]))
    body = msg.get_body(preferencelist=("plain", "html"))
    if body is not None:
        content = body.get_content()
        if body.get_content_type() == "text/html":
            content = _html_text(content)
        out.append("")
        out.append(content[:max_body])
    atts = []
    for part in msg.iter_attachments():
        payload = part.get_payload(decode=True) or b""
        atts.append("%s (%s, %d bytes)" % (part.get_filename() or "unnamed", part.get_content_type(), len(payload)))
    if atts:
        out.append("")
        out.append("attachments: " + "; ".join(atts))
    return "\n".join(out)


def attachments(data):
    """[(filename, content_type, bytes)]"""
    return [(p.get_filename() or "attachment", p.get_content_type(), p.get_payload(decode=True) or b"") for p in parse(data).iter_attachments()]


def write(path, sender, to, subject, body, cc=None, attachments=None, in_reply_to=None, date=None, html_body=None):
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = ", ".join(to) if isinstance(to, (list, tuple)) else to
    if cc:
        msg["Cc"] = ", ".join(cc) if isinstance(cc, (list, tuple)) else cc
    msg["Subject"] = subject
    msg["Date"] = date or email.utils.formatdate(localtime=False)
    msg["Message-ID"] = email.utils.make_msgid()
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    for a in attachments or []:
        with open(a, "rb") as f:
            data = f.read()
        ctype = mimetypes.guess_type(a)[0] or "application/octet-stream"
        maintype, subtype = ctype.split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=os.path.basename(a))
    with open(path, "wb") as f:
        f.write(msg.as_bytes())
    return {"path": path, "bytes": os.path.getsize(path), "attachments": len(attachments or [])}
