# Twilio campaign wording (resubmission after error 30923)

Edit and resubmit the rejected campaign. Don't delete it. Do this only after the new
website pages are live, because reviewers open them.

Leave anything not listed here as it is.

## Campaign description

MM Freediving provides freediving instruction in Jupiter, Florida. This campaign sends text messages to customers who have opted in, answering questions about courses, scheduling, and pricing and sharing booking links and confirmations. Recipients opt in through an optional checkbox on the website contact form, by pressing 1 on our missed-call greeting, or by texting us first. Agreeing to texts is never required to book, call, or contact us. MM Freediving is the trade name of the sole proprietor registered on this brand. The business does not buy phone numbers or send to purchased lists.

## Sample message #1

Hi, this is the automated assistant for MM Freediving. Sorry we missed your call! Are you looking to book, or do you have a question I can help with? Msg frequency varies. Msg & data rates may apply. Reply HELP for help, STOP to opt out.

## Sample message #2

MM Freediving: our 2-day PFI Level 1 Freediver course is $500 per person. Want me to send the booking link? Reply STOP to opt out.

## Sample message #3

MM Freediving: you can pick your weekend and reserve a spot with a $200 deposit here: https://mmfreediving.com/booking.html. Reply HELP for help, STOP to opt out.

## End user consent (message flow)

Replace `[YOUR 561 NUMBER]` with the Twilio number.

Texts are optional. Consent is never a condition of purchase or of using any service: customers can book, call, leave a voicemail or email without agreeing to texts. End users opt in one of three ways. (1) Website: at https://mmfreediving.com/sms.html they can send a question by email. The mobile number field is optional, and a separate, optional checkbox, unchecked by default, reads: "Optional: I agree to receive recurring text messages from MM Freediving about courses, scheduling, and bookings at the number above. Message frequency varies. Message and data rates may apply. Reply STOP to opt out, HELP for help. Consent is not a condition of purchase or of using any of our services." The form can be sent without it. (2) Phone: when a call to MM Freediving is missed, a recorded greeting says: "If you'd like our automated assistant to text you at this number about your call, press 1. Message frequency varies. Message and data rates may apply. Reply stop at any time to opt out, or help for help. Texts are optional. To leave a message instead, stay on the line." Only callers who press 1 are texted, and the key press is logged with the number and time. (3) Text: the customer texts MM Freediving first at [YOUR 561 NUMBER] with a question, and we reply to it. Terms and Conditions: https://mmfreediving.com/terms.html. Privacy Policy: https://mmfreediving.com/privacy.html (mobile numbers are not shared with third parties or affiliates for marketing).

## Keep in step with the app

The phone wording is `TEXT_OFFER` in `app/main.py`. The checkbox wording is in
`website/sms.html`. If either changes, change it here and in Twilio too.
