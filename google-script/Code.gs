/**
 * Dockline mail sender. Sends the AI's replies from the Gmail account that owns
 * this script, for hosts that block normal email sending (Render's free plan).
 * Setup steps are in EMAIL_SETUP.md.
 */

/** Run this once by hand. It asks for Gmail permission and prints the secret. */
function setup() {
  var props = PropertiesService.getScriptProperties();
  if (!props.getProperty('SECRET')) {
    props.setProperty('SECRET', (Utilities.getUuid() + Utilities.getUuid()).replace(/-/g, ''));
  }
  GmailApp.getAliases(); // proves the Gmail permission was granted
  console.log('GMAIL_SCRIPT_SECRET = ' + props.getProperty('SECRET'));
}

/** Called by the Dockline backend. Does nothing without the right secret. */
function doPost(e) {
  try {
    var data = JSON.parse(e.postData.contents);
    var secret = PropertiesService.getScriptProperties().getProperty('SECRET');
    if (!secret || data.secret !== secret) return answer_({ ok: false, error: 'bad secret' });
    if (data.check) return answer_({ ok: true });
    if (!data.to || !data.body) return answer_({ ok: false, error: 'missing to or body' });

    // If the backend retries because our answer got lost, don't send twice.
    var lock = LockService.getScriptLock();
    lock.waitLock(20000);
    try {
      var cache = CacheService.getScriptCache();
      if (data.id && cache.get(data.id)) return answer_({ ok: true, duplicate: true });
      send_(data);
      if (data.id) cache.put(data.id, '1', 21600); // 6 hours, the maximum
    } finally {
      lock.releaseLock();
    }
    return answer_({ ok: true });
  } catch (err) {
    return answer_({ ok: false, error: String(err) });
  }
}

function send_(data) {
  var options = { name: data.name || '' };
  var original = data.inReplyTo ? findMessage_(data.inReplyTo, data.to) : null;
  if (original) {
    original.reply(data.body, options); // stays in the customer's email thread
  } else {
    GmailApp.sendEmail(data.to, data.subject, data.body, options);
  }
}

/** The customer's latest email in that thread, or null if it can't be found. */
function findMessage_(messageId, sender) {
  var threads = GmailApp.search('rfc822msgid:' + messageId.replace(/[<>\s]/g, ''), 0, 1);
  if (!threads.length) return null;
  var messages = threads[0].getMessages();
  for (var i = messages.length - 1; i >= 0; i--) {
    if (messages[i].getFrom().toLowerCase().indexOf(sender.toLowerCase()) !== -1) return messages[i];
  }
  return null;
}

function answer_(result) {
  return ContentService.createTextOutput(JSON.stringify(result))
    .setMimeType(ContentService.MimeType.JSON);
}
