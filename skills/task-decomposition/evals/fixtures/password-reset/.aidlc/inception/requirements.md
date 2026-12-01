# Requirements: Password reset

- **BR-1**: A reset token is single-use and expires after 30 minutes.
- **BR-2**: Responses never reveal whether an email is registered.
- **FR-1**: Request reset (refs BR-2)
  - Given any email address
  - When POST /password-reset is called
  - Then the API returns 202 and, if the account exists, an email with a token is queued
- **FR-2**: Confirm reset (refs BR-1)
  - Given a valid unexpired token
  - When POST /password-reset/confirm is called with a new password
  - Then the password is updated and the token is invalidated
- **FR-3**: Expired or reused token is rejected (refs BR-1)
  - Given an expired or already-used token
  - When POST /password-reset/confirm is called
  - Then the API returns 400 and the password is unchanged
- **NFR-1**: Tokens are generated with `secrets.token_urlsafe(32)` and stored hashed.
