
import { useEffect, useState } from "react";
import { apiRequest } from "../api";

export default function ProfilePage({ role }) {
  const [profile, setProfile] = useState({
    username: "",
    first_name: "",
    last_name: "",
    email: ""
  });

  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    apiRequest("/api/auth/profile/")
      .then(data => setProfile(data))
      .catch(err => setError(err.message))
      .finally(() => setLoading(false));
  }, []);

  function handleChange(e) {
    setProfile({
      ...profile,
      [e.target.name]: e.target.value
    });
  }

  async function handleSubmit(e) {
    e.preventDefault();

    setMessage("");
    setError("");
    setSaving(true);

    try {
      const data = await apiRequest(
        "/api/auth/profile/",
        "POST",
        {
          first_name: profile.first_name,
          last_name: profile.last_name,
          email: profile.email
        }
      );

      setProfile(data);
      setMessage("Profile updated successfully.");
    } catch (err) {
      setError(err.message);
    } finally {
      setSaving(false);
    }
  }

  if (loading) {
    return <p>Loading profile...</p>;
  }

  return (
    <section>
      <h1>My Profile</h1>

      <div className="card">
        <form onSubmit={handleSubmit}>
          <label>Username</label>
          <input
            value={profile.username}
            disabled
          />

          <label>First Name</label>
          <input
            name="first_name"
            value={profile.first_name}
            onChange={handleChange}
          />

          <label>Last Name</label>
          <input
            name="last_name"
            value={profile.last_name}
            onChange={handleChange}
          />

          <label>Email</label>
          <input
            type="email"
            name="email"
            disabled={!profile.can_change_password}
            value={profile.email}
            onChange={handleChange}
          />

          <button type="submit" disabled={saving}>
            {saving ? "Saving..." : "Save Changes"}
          </button>
        </form>

        {message && <p role="status">{message}</p>}
        {error && <p className="error" role="alert">{error}</p>}
      </div>
      {profile.can_change_password && <ChangePassword />}
      {role === "sponsor" && <OrganizationSettings />}
    </section>
  );
}


function OrganizationSettings() {
  const [organization, setOrganization] = useState(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    apiRequest("/api/sponsor/organization/")
      .then(data => setOrganization(data))
      .catch(err => setError(err.message));
  }, []);

  function change(e) {
    setOrganization({
      ...organization,
      [e.target.name]: e.target.value
    });
  }

  async function save(e) {
    e.preventDefault();
    setSaving(true);
    setMessage("");
    setError("");

    try {
      const data = await apiRequest(
        "/api/sponsor/organization/",
        "POST",
        {
          name: organization.name,
          description: organization.description,
          points_per_dollar: organization.points_per_dollar
        }
      );

      setOrganization(data);
      setMessage("Organization updated successfully.");
    } catch (err) {
      setError(err.message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="card" style={{ marginTop: 20 }}>
      <h2>Organization Settings</h2>

      {organization && (
        <form onSubmit={save}>
          <label>Organization Name</label>
          <input
            name="name"
            value={organization.name}
            onChange={change}
            required
          />

          <label>Description</label>
          <textarea
            name="description"
            value={organization.description}
            onChange={change}
          />

          <label>Points Per Dollar</label>
          <input
            type="number"
            name="points_per_dollar"
            min="0.0001"
            max="99999999.9999"
            step="0.0001"
            value={organization.points_per_dollar}
            onChange={change}
            required
          />

          {Number(organization.points_per_dollar) > 0 && (
            <p>
              1 point = $
              {(1 / Number(organization.points_per_dollar)).toFixed(6)}
            </p>
          )}

          <button disabled={saving}>
            {saving ? "Saving..." : "Save Organization Settings"}
          </button>
        </form>
      )}

      {message && <p>{message}</p>}
      {error && <p className="error">{error}</p>}
    </div>
  );
}


function ChangePassword() {
  const [passwords, setPasswords] = useState({
    old_password: "",
    new_password1: "",
    new_password2: ""
  });

  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  function change(e) {
    setPasswords({
      ...passwords,
      [e.target.name]: e.target.value
    });
  }

  async function save(e) {
    e.preventDefault();
    setMessage("");
    setError("");

    if (passwords.new_password1 !== passwords.new_password2) {
      setError("New passwords do not match.");
      return;
    }

    setSaving(true);

    try {
      await apiRequest(
        "/api/auth/profile/",
        "POST",
        {
          action: "change_password",
          ...passwords
        }
      );

      setPasswords({
        old_password: "",
        new_password1: "",
        new_password2: ""
      });

      setMessage("Password changed successfully.");
    } catch (err) {
      setError(err.message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="card" style={{ marginTop: 20 }}>
      <h2>Change Password</h2>

      <form onSubmit={save}>
        <label>Current Password</label>
        <input
          type="password"
          name="old_password"
          value={passwords.old_password}
          onChange={change}
          autoComplete="current-password"
          required
        />

        <label>New Password</label>
        <input
          type="password"
          name="new_password1"
          value={passwords.new_password1}
          onChange={change}
          autoComplete="new-password"
          required
        />

        <label>Confirm New Password</label>
        <input
          type="password"
          name="new_password2"
          value={passwords.new_password2}
          onChange={change}
          autoComplete="new-password"
          required
        />

        <button disabled={saving}>
          {saving ? "Saving..." : "Change Password"}
        </button>
      </form>

      {message && <p>{message}</p>}
      {error && <p className="error">{error}</p>}
    </div>
  );
}
