import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { apiRequest } from "../api";

export function ForgotPasswordPage() {
  const [username, setUsername] = useState("");
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState("");

  async function submit(e) {
    e.preventDefault();
    setBusy(true);
    setError("");

    try {
      const result = await apiRequest(
        "/passwordchange/",
        "POST",
        new URLSearchParams({ username })
      );

      if (!result.success) {
        throw new Error("Unable to complete request.");
      }

      setSent(true);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-screen">
      <div className="login-card">
        <h1>Good Driver Incentive Program</h1>
        <h2>Reset Password</h2>

        {sent ? (
          <p>
            If an account exists with that username,
            a password reset link has been sent.
            Please check your inbox.
          </p>
        ) : (
          <>
            <p>Enter your username to receive a password reset link.</p>

            <form onSubmit={submit}>
              <label htmlFor="reset-username">Username</label>
              <input
                id="reset-username"
                type="text"
                value={username}
                onChange={e => setUsername(e.target.value)}
                autoComplete="username"
                required
              />

              <button disabled={busy}>
                {busy ? "Sending..." : "Send Reset Email"}
              </button>
            </form>
          </>
        )}

        {error && <p className="error">{error}</p>}

        <div className="login-links">
          <Link to="/login">Back to Login</Link>
        </div>
      </div>
    </div>
  );
}


export function ResetPasswordPage() {
  const { uid } = useParams();

  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [valid, setValid] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState("");

  const url = `/account/setup/${encodeURIComponent(uid)}/set-password/`;

  useEffect(() => {
    if (uid === "invalid") {
      setLoading(false);
      return;
    }

    apiRequest(url)
      .then(data => setValid(data.valid === true))
      .catch(err => setError(err.message))
      .finally(() => setLoading(false));
  }, [uid]);

  async function submit(e) {
    e.preventDefault();
    setError("");

    if (password !== confirm) {
      setError("Passwords do not match.");
      return;
    }

    setBusy(true);

    try {
      const result = await apiRequest(
        url,
        "POST",
        new URLSearchParams({
          new_password1: password,
          new_password2: confirm,
        })
      );

      if (!result.success) {
        throw new Error("Unable to reset password.");
      }

      setPassword("");
      setConfirm("");
      setDone(true);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-screen">
      <div className="login-card">
        <h1>Good Driver Incentive Program</h1>
        <h2>Choose New Password</h2>

        {loading ? (
          <p>Checking reset link...</p>
        ) : done ? (
          <p>Password successfully updated.</p>
        ) : !valid ? (
          <>
            <p>This password reset link is invalid or expired.</p>
            <Link to="/forgot-password">
              Request a new reset link
            </Link>
          </>
        ) : (
          <form onSubmit={submit}>
            <label htmlFor="new-password">New Password</label>
            <input
              id="new-password"
              type="password"
              value={password}
              onChange={e => setPassword(e.target.value)}
              autoComplete="new-password"
              required
            />

            <label htmlFor="confirm-password">Confirm Password</label>
            <input
              id="confirm-password"
              type="password"
              value={confirm}
              onChange={e => setConfirm(e.target.value)}
              autoComplete="new-password"
              required
            />

            <button disabled={busy}>
              {busy ? "Saving..." : "Reset Password"}
            </button>
          </form>
        )}

        {error && <p className="error">{error}</p>}

        <div className="login-links">
          <Link to="/login">Back to Login</Link>
        </div>
      </div>
    </div>
  );
}
