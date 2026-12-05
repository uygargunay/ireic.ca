# ireic.ca
ireic website

## IREI Network

The website links to `/network/join`. Staff sign in at `/network/admin/send-email` to compose plain-text campaigns, select a topic, see its eligible recipient count, and monitor delivery status. General updates reach confirmed subscribers who keep that preference, including people who skip their profile. Topic-specific campaigns reach those who selected that topic. Each address receives a separate message. Incoming inquiries go to network@ireic.ca.

### Deployment

Run the application with Python 3.11+ on one persistent host. The web process and scheduled worker must share the same private local SQLite file, application secret and environment. Host the Python package outside the public document root. A static-only hosting plan needs a backend host and a same-origin reverse proxy for `/network/*`. Confirm the live host supports this arrangement before publishing the homepage change.

1. From the repository root, install `python -m pip install -r network_app/requirements.txt` into a virtual environment.
2. Configure these environment variables using the hosting service's secret settings.

| Variable | Setting |
| --- | --- |
| NETWORK_ORIGIN | Public HTTPS origin, e.g. https://ireic.ca |
| NETWORK_DB | Absolute path outside the website directory, in a private durable folder writable by the service account |
| NETWORK_SECRET | Persistent random signing key. Generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| NETWORK_MAILING_ADDRESS | IREI's actual business mailing address for signup and email footers |
| NETWORK_SMTP_HOST, NETWORK_SMTP_PORT | Mail provider's authenticated submission host and port |
| NETWORK_SMTP_MODE | starttls (typically 587) or tls (typically 465) |
| NETWORK_SMTP_USER, NETWORK_SMTP_PASSWORD | Provider credentials authorized for network@ireic.ca |
| NETWORK_PORT | Optional web listener port, default 8081 |
| NETWORK_BATCH_SIZE | Optional maximum messages per worker run, default 50. Set to the provider's permitted rate and schedule |

Create a file named `network-settings.json` in the same private folder as the SQLite database. Enter your chosen admin password directly and save the file. Replace the example text below. Keep the file outside the public website and out of Git. Restart the application after changing it.

```json
{
  "admin_password": "replace with your own password"
}
```

Hosts with a private environment settings panel can alternatively set `NETWORK_ADMIN_PASSWORD`; that setting takes precedence over the file.

3. Start `python -m network_app.serve` as a supervised service. It initializes the database and binds to loopback. Forward HTTPS requests under `/network/` to this listener with the complete path and query. Keep static paths with the existing web server. Terminate HTTPS at the proxy. Exclude personal link paths from access logs and analytics. Apply client-level throttling at the proxy. The application additionally throttles by address and by the immediate peer (which may be the proxy).
4. Schedule `python -m network_app.worker` every minute from the repository root using the same environment. Configure one scheduled instance with overlapping runs disabled. Both commands create the schema on first use. Restrict database, journal and backup files to authorized service accounts. Take consistent backups using SQLite's backup API or the SQLite shell's .backup command.
5. Verify the mailbox provider allows campaign sending at the intended volume. Use the provider's domain-specific SPF authorization and DKIM selector/key. Review existing SPF and DMARC records before editing DNS. Check alignment and authentication results in a received test message, then verify replies arrive at network@ireic.ca.
6. Before launch, run the signup and unsubscribe flow with a staff mailbox and send a general campaign to that address. Check the queue, sender identity and rendered links before opening public registration.

A temporary SMTP rejection can retry after five minutes. Permanent rejections are marked failed. A connection loss or interrupted send can leave the outcome uncertain. Check the provider log before manually scheduling any replacement. “Accepted” records SMTP acceptance. Monitor provider bounces separately. Keep the signing key stable to preserve emailed links. Rotating it invalidates existing personal links and staff sessions. Active subscribers can request fresh links at `/network/access`.

### Local verification

Install the runtime requirements plus `aiosmtpd`, then run `python -m unittest network_app.test_flow`. The integration test creates a disposable database and uses a loopback SMTP inbox. It covers explicit consent, confirmation, a duplicate signup, optional profiles, campaign idempotency, topic and unsubscribe exclusions, and confirmed resubscription.
