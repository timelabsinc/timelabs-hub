#!/usr/bin/env python3
"""Build 04-supporting-doc-v3.docx for the Meta App Review resubmission (Instagram Login version).

Reads the Instagram app id from .env and the connected account from data/ig_connection.json so
the document matches what the reviewer sees. Run again after the connect flow to refresh values.
"""
import os
import sys

from docx import Document
from docx.shared import Pt

sys.path.insert(0, "/root/ops-dashboard")
import ig_token_store as store  # noqa: E402

OUT = "/srv/timelabs-drop/app review/resubmission/04-supporting-doc-v3.docx"
META_APP_ID = "945758385212047"
BUSINESS_ID = "933329675684088"


def main():
    env = store.read_env()
    conn = store.load_conn()
    acct = conn.get("account") or {}
    ig_app_id = env.get("IG_APP_ID") or "(Instagram app ID, see App Dashboard)"
    ig_username = acct.get("username") or "timelabs.co"
    ig_id = acct.get("user_id") or acct.get("id") or "17841477843904065"

    d = Document()
    style = d.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    d.add_heading("Supporting Documentation for App Review", 0)
    d.add_paragraph("Timelabs Co, operated by Mansuri Global Ventures")
    d.add_paragraph(f"App: Timelabs Co APPs (Meta App ID {META_APP_ID}). Instagram API with Instagram Login. "
                    "Prepared September 2026, second submission.")

    d.add_heading("1. Summary", 1)
    d.add_paragraph(
        "This app is a single-tenant internal tool. It serves one Instagram professional account, "
        f"@{ig_username}, which we own. No third-party business connects to it. There is no consumer signup "
        "and no public login.")
    d.add_paragraph(
        "Timelabs Co is a direct-to-consumer custom watch brand based in Mumbai, India. Most of our sales begin "
        "as an Instagram comment or a direct message. This app receives those messages and comments, answers "
        "them, and hands the conversation to a member of our team when a person is needed.")
    d.add_paragraph(
        "Change since the first submission: the app now uses Instagram API with Instagram Login "
        "(graph.instagram.com, Instagram User access token). It no longer uses a Facebook Page or any "
        "pages_* permission. Three permissions are requested.")

    d.add_heading("2. Identifiers", 1)
    rows = [
        ("App name", "Timelabs Co APPs"),
        ("Meta App ID", META_APP_ID),
        ("Instagram App ID", str(ig_app_id)),
        ("Business portfolio ID", f"{BUSINESS_ID} (verified)"),
        ("Instagram account", f"@{ig_username}, ID {ig_id}"),
        ("Graph API host and version", f"graph.instagram.com, {store.GRAPH_VERSION}"),
        ("Legal entity (data controller)", "Mansuri Global Ventures"),
        ("Registered address", "603, Yari Road, near Sai Baba Mandir, Andheri West, Mumbai 400053, India"),
        ("Website", "https://timelabsco.in/"),
    ]
    t = d.add_table(rows=0, cols=2)
    t.style = "Light Grid Accent 1"
    for k, v in rows:
        r = t.add_row().cells
        r[0].text, r[1].text = k, v

    d.add_heading("3. How the app obtains access", 1)
    d.add_paragraph(
        "Business Login for Instagram is used once, by our own administrator, on an internal connection screen "
        "(https://ops.timelabsco.in/ops/meta-connect/, staff login required). The administrator logs in to "
        "Instagram as the business account and approves the three permissions on Meta's consent screen.")
    d.add_paragraph(
        "The authorization code is exchanged on our server for a short-lived token and then for a 60-day "
        "Instagram User access token. The token is stored on our server and refreshed on a schedule. Every later "
        "Graph API call uses it. The connection screen then reads the account (GET /me), subscribes the account to "
        "our webhook (POST /me/subscribed_apps) and reads its recent media (GET /me/media). The full flow, from "
        "logged out to connected, is the first scene of the screencast.")
    d.add_paragraph(
        "Facebook Login is not used. No login is offered to customers. Reviewers cannot perform the connection "
        "step because it requires the credentials of our business account; the customer side is fully testable "
        "with the supplied Instagram test account.")

    d.add_heading("4. Permissions and the calls they support", 1)
    perms = [
        ("instagram_business_basic",
         "Identify the connected account and read the posts and reels it has published, so a comment or message "
         "can be matched to the watch shown in the post.",
         ["GET /me?fields=id,user_id,username,name,profile_picture_url,account_type,followers_count,media_count",
          "GET /me/media?fields=id,caption,media_type,media_product_type,thumbnail_url,permalink,timestamp",
          "GET /{ig-user-id}/media (reel to product mapping)"]),
        ("instagram_business_manage_messages",
         "Receive direct messages sent to our account and reply to them with text, quick replies and product "
         "cards. Read the sender's name, username and profile picture for the staff inbox. Send one private reply "
         "in Direct to someone who commented on our post.",
         ["POST /me/messages (text, quick replies, generic template, audio, sender_action typing_on and mark_seen)",
          "POST /me/messages with recipient.comment_id (private reply)",
          "GET /{igsid}?fields=name,username,profile_pic",
          "webhook fields: messages, messaging_postbacks, messaging_seen, message_reactions, messaging_referral"]),
        ("instagram_business_manage_comments",
         "Read comments left on our own posts and reels and post a public reply under the comment. Applies only "
         "to media published by our own account.",
         ["POST /{comment-id}/replies", "webhook field: comments"]),
    ]
    for name, why, calls in perms:
        d.add_heading(name, 2)
        d.add_paragraph(why)
        for c in calls:
            d.add_paragraph(c, style="List Bullet")

    d.add_heading("5. Webhook configuration", 1)
    d.add_paragraph("Callback: https://ops.timelabsco.in/n8n/webhook/timelabsco/instagram-dm-v2")
    d.add_paragraph("Object: instagram. Fields: " + ", ".join(store.WEBHOOK_FIELDS) + ".")
    d.add_paragraph(
        "Every incoming payload is verified against the Instagram app secret (X-Hub-Signature-256) before it is "
        "processed. Events are de-duplicated by message id and comment id, and comments made by our own account "
        "are skipped.")

    d.add_heading("6. Where the app runs", 1)
    d.add_paragraph(
        "The automation and the staff dashboard run on servers we rent and administer ourselves. The staff "
        "dashboard displays conversations, customer names and profile pictures, and our own posts. It sits on an "
        "access-controlled domain that is not reachable by external users and is shown in full in the screencast.")

    d.add_heading("7. How to test", 1)
    steps = [
        "Sign in at https://ops.timelabsco.in/meta-review/ with the app credentials given in the test credentials "
        "field. Click \"Connect your Instagram professional account\", log in with your own Instagram professional "
        "account and approve the three permissions. The page then shows that account's username, name, profile "
        "picture, account type, follower and post counts and recent posts (instagram_business_basic).",
        "Messaging runs on our account @timelabs.co. In the Instagram mobile app, open "
        "https://www.instagram.com/timelabs.co/ and tap Message. Send \"hi\": within 30 seconds you receive a "
        "welcome message and a menu of options (quick replies).",
        "Tap \"Browse\" (\"Continue Browsing\" on a return visit) and pick any option. The next reply includes "
        "product cards with prices and a link.",
        "Type a question in your own words, for example \"where is my order\". You receive a relevant reply, or a "
        "message that a member of our team will follow up.",
        "Comments: open the reel https://www.instagram.com/reel/DdH5wnVI1ZK/ (backup: "
        "https://www.instagram.com/reel/Dcq7vLtsQ6S/) and comment \"COD\" (for example \"COD?\"). Within 30 seconds a "
        "public reply appears under your comment and a private reply arrives in your Direct inbox.",
        "The app is on Standard Access. If your account receives no reply because it holds no role on the app, "
        "reply to the submission with your test account's Instagram username and we will add it as an Instagram "
        "Tester within the hour. No Instagram credentials are included in this submission.",
    ]
    for s in steps:
        d.add_paragraph(s, style="List Number")

    d.add_heading("8. Which part of the screencast covers which permission", 1)
    t = d.add_table(rows=1, cols=2)
    t.style = "Light Grid Accent 1"
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "Scene", "Permissions demonstrated"
    for a, b in [
        ("1. Connect the account (0:00 to 1:57)", "instagram_business_basic (account read, recent posts, webhook subscription)"),
        ("2. Direct messages (1:57 to 4:07)", "instagram_business_manage_messages (bot reply, name and picture in the inbox, reply typed in the dashboard arriving in Instagram)"),
        ("3. Comments (4:12 to 4:55)", "instagram_business_manage_comments (public reply) and instagram_business_manage_messages (private reply)"),
        ("4. Reel mapping (6:20 to 6:55)", "instagram_business_basic (media read)"),
    ]:
        r = t.add_row().cells
        r[0].text, r[1].text = a, b

    d.add_heading("9. Data handling", 1)
    d.add_paragraph(
        "Data controller: Mansuri Global Ventures, 603, Yari Road, near Sai Baba Mandir, Andheri West, Mumbai "
        "400053, India.")
    d.add_paragraph(
        "What we receive and store: the Instagram-scoped user ID, name, username and profile picture of a person "
        "who messages or comments on our account, the content of their message or comment, the ID of the post it "
        "relates to, and any enquiry or order details they give us.")
    d.add_paragraph("Processors with access to this data:")
    d.add_paragraph(
        "Contabo Asia Private Limited. Hosting infrastructure. Data is stored on servers in India. Contabo GmbH, "
        "the parent company in Germany, can access the infrastructure remotely for support.", style="List Bullet")
    d.add_paragraph(
        "Groq, Inc. Model inference. Customer message text is sent to their API to generate a reply, which is "
        "returned to the same conversation. Processed in the United States and other countries where Groq "
        "maintains operations.", style="List Bullet")
    d.add_paragraph(
        "Our workflow automation and our database are self-hosted on our own servers. They are not third-party "
        "services and no platform data leaves our infrastructure through them.")
    d.add_paragraph(
        "Deauthorization and data deletion: Meta's deauthorize callback and data deletion request URL point to "
        "https://ops.timelabsco.in/ops/meta-connect/deauthorize and /data-deletion. A deletion request returns a "
        "confirmation code and a status URL as required.")

    d.add_heading("10. What we do not do", 1)
    for s in [
        "We do not read or reply to comments or messages on any account other than our own.",
        "We do not message anyone who has not messaged us or commented on our content first.",
        "We do not send promotional, unsolicited or re-engagement messages, and we do not use message tags.",
        "We do not use platform data for advertising, measurement or profiling.",
        "We do not sell platform data or share it with any party other than the processors named above.",
        "We do not publish content, read insights or access any Facebook Page through this app.",
    ]:
        d.add_paragraph(s, style="List Bullet")

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    d.save(OUT)
    print(f"written {OUT} (Instagram app id: {ig_app_id}, account @{ig_username})")


if __name__ == "__main__":
    main()
