/**
 * Mail hook for Borrowed, run as a Google Apps Script web app.
 *
 * Render's free tier blocks SMTP, so the server sends sign-in codes and
 * reminders here over HTTPS, and this script sends them from your Gmail.
 * Consumer Gmail accounts can send about 100 emails a day this way.
 *
 * Setup:
 * 1. Open https://script.google.com, create a new project, and paste this file.
 * 2. Replace the SECRET value with a long random phrase of your own.
 *    Use the same phrase for MAIL_WEBHOOK_SECRET in Render. Don't share it.
 * 3. Deploy > New deployment > Web app. Execute as: Me. Who has access: Anyone.
 * 4. Approve the permission to send email as you.
 * 5. Copy the web app URL (ending in /exec) into Render as MAIL_WEBHOOK_URL.
 */
const SECRET = 'replace-with-a-long-random-phrase';
const ALLOWED_DOMAIN = 'rvce.edu.in';

function doPost(e) {
  let data;
  try {
    data = JSON.parse(e.postData.contents);
  } catch (error) {
    return reply({ok: false, error: 'invalid request'});
  }
  if (SECRET.indexOf('replace-with') === 0 || data.secret !== SECRET) {
    return reply({ok: false, error: 'unauthorized'});
  }
  const to = String(data.to || '').trim().toLowerCase();
  if (!/^[^@\s]+@[^@\s]+$/.test(to) || to.split('@')[1] !== ALLOWED_DOMAIN) {
    return reply({ok: false, error: 'recipient not allowed'});
  }
  MailApp.sendEmail({
    to: to,
    subject: String(data.subject || '').slice(0, 200),
    body: String(data.body || '').slice(0, 5000),
    name: 'Borrowed',
  });
  return reply({ok: true});
}

function reply(result) {
  return ContentService.createTextOutput(JSON.stringify(result)).setMimeType(ContentService.MimeType.JSON);
}
