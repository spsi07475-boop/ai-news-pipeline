import { useState } from "react";
import { changeAdminPassword } from "../services/newsApi";

export default function AdminSecurity() {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [message, setMessage] = useState({ error: "", success: "" });

  async function submit(event) {
    event.preventDefault();
    setMessage({ error: "", success: "" });
    if (next !== confirm) return setMessage({ error: "New password and confirmation do not match.", success: "" });
    if (next.length < 8) return setMessage({ error: "New password must contain at least 8 characters.", success: "" });
    try {
      const result = await changeAdminPassword(current, next);
      setMessage({ error: "", success: result.message || "Password changed successfully." });
      setCurrent(""); setNext(""); setConfirm("");
    } catch (err) {
      setMessage({ error: err.message || "Unable to change the password.", success: "" });
    }
  }

  return <div className="page-shell max-w-xl"><h1 className="section-title">Admin security</h1><p className="mt-2 text-patrika-muted">Change the Admin APK password securely.</p>
    <form onSubmit={submit} className="mt-6 space-y-4 rounded-xl border bg-white p-5 dark:bg-patrika-dark-surface">
      {message.error ? <p className="rounded bg-red-50 p-3 text-red-800">{message.error}</p> : null}{message.success ? <p className="rounded bg-emerald-50 p-3 text-emerald-800">{message.success}</p> : null}
      {[["Current password", current, setCurrent, 1], ["New password", next, setNext, 8], ["Confirm new password", confirm, setConfirm, 8]].map(([label, value, setter, min]) => <label key={label} className="block text-sm font-bold">{label}<input required type="password" minLength={min} maxLength={128} value={value} onChange={(e) => setter(e.target.value)} className="mt-2 w-full rounded-lg border p-3 font-normal dark:bg-patrika-dark" /></label>)}
      <button className="rounded-lg bg-patrika-navy px-5 py-3 font-bold text-white">Change password</button>
    </form>
  </div>;
}
