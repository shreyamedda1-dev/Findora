FINDORA - Starter project
=========================

WHAT THIS VERSION DOES
- Public users can register, log in, submit private lost-item reports and submit ownership proof.
- Public users cannot browse or access found-item records.
- Only an administrator can add/view found-item records and review claims.
- Passwords are stored as hashes, not plain text.
- Admin accounts are created through a terminal command, not through public registration.

REQUIREMENTS
- MacBook Air M4
- Python 3
- VS Code (recommended)

START ON MAC
1. Unzip the Findora folder.
2. Open the Findora folder in VS Code.
3. Open Terminal > New Terminal.
4. Run:

   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt

5. Create an admin account:

   flask --app app create-admin

   Enter an admin name, email and a strong password when prompted.
   Keep these credentials private.

6. Start the website:

   python app.py

7. Open this address in your browser:

   http://127.0.0.1:5000

8. Create a normal user account using the Register page.
   Use the admin credentials only on the Login page to open the admin panel.

IMPORTANT SECURITY NOTES
- This is a local college-project starter, not a production deployment.
- Before deployment, set a long random FINDORA_SECRET_KEY environment variable.
- Set debug=False for deployment.
- Add CSRF protection, rate limiting, email verification, secure HTTPS cookies,
  audit logs, secure evidence-file storage and backups before real-world use.
- Do not collect passwords, PINs, full card numbers or unnecessary sensitive data.
- Do not tell a claimant that an item is definitely theirs based only on text similarity.
  Admins must independently verify ownership.
- Evidence upload is not implemented yet; this version records an evidence reference
  so you can add secure file uploads in a later phase.

DATABASE
The SQLite database file (findora.db) is created automatically when the app starts.
