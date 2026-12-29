import type { User } from "@/services/api";
import { AmbientWave } from "@/components/ambient-wave";
import { BrandMark } from "@/components/brand-mark";
import { useEffect, useState, type FormEvent, type PointerEvent } from "react";
import { ArrowRightToLine, Eye, EyeOff, KeyRound, LockKeyhole, Mail, UserRound } from "lucide-react";
import robot from "@/assets/auth-robot-social.png";
import stage from "@/assets/auth-hologram-stage.png";
import { currentAccount, register, resetPassword, signIn, signOut } from "@/services/demo-auth";
import "@/animations/auth-scene.css";
import "./auth-page.css";

type Mode = "sign-in" | "sign-up" | "recovery";
type FieldProps = {
  label: string;
  name: string;
  icon: typeof Mail;
  type?: "text" | "email" | "password";
  autoComplete?: string;
  minLength?: number;
};

function Field({ label, name, icon: Icon, type = "text", autoComplete, minLength }: FieldProps) {
  const [visible, setVisible] = useState(false);
  const password = type === "password";

  return (
    <div className="auth-field">
      <Icon className="auth-field__icon" aria-hidden="true" />
      <input
        aria-label={label}
        name={name}
        placeholder={label}
        type={visible ? "text" : type}
        autoComplete={autoComplete}
        minLength={minLength}
        maxLength={type === "email" ? 254 : 128}
        required
      />
      {password && (
        <button
          className="auth-field__reveal"
          type="button"
          aria-label={visible ? `Hide ${label.toLowerCase()}` : `Show ${label.toLowerCase()}`}
          onClick={() => setVisible(!visible)}
        >
          {visible ? <EyeOff aria-hidden="true" /> : <Eye aria-hidden="true" />}
        </button>
      )}
    </div>
  );
}

export function AuthPage({ openDashboard }: { openDashboard: () => void }) {
  const [mode, setMode] = useState<Mode>("sign-in");
  const [account, setAccount] = useState<User|null>(null);
  useEffect(() => { let active=true; currentAccount().then(value=>{if(active)setAccount(value);}).catch(()=>{}); return ()=>{active=false;}; },[]);
  const [recoveryCode, setRecoveryCode] = useState("");
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const signup = mode === "sign-up";
  const recovery = mode === "recovery";
  const action = signup ? "Sign up" : recovery ? "Reset password" : "Sign in";

  function changeMode(next: Mode) {
    setError("");
    setStatus("");
    setMode(next);
  }

  function moveScene(event: PointerEvent<HTMLDivElement>) {
    if (event.pointerType === "touch") return;
    const area = event.currentTarget;
    const bounds = area.getBoundingClientRect();
    const radius = bounds.width / 2;
    const pointerX = (event.clientX - bounds.left - radius) / radius;
    const pointerY = (event.clientY - bounds.top - radius) / radius;
    const distance = Math.max(1, Math.hypot(pointerX, pointerY));
    const x = pointerX / distance;
    const y = pointerY / distance;
    const travel = Math.min(radius * 0.12, 34);

    area.style.setProperty("--scene-x", `${x * travel}px`);
    area.style.setProperty("--scene-y", `${y * travel}px`);
    area.style.setProperty("--scene-tilt-x", `${-y * 8}deg`);
    area.style.setProperty("--scene-tilt-y", `${x * 8}deg`);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const fields = new FormData(event.currentTarget);
    const read = (name: string) => String(fields.get(name) ?? "");
    const email = read("email").trim().toLowerCase();
    const password = read("password");
    setError("");
    setStatus("");

    if (mode !== "sign-in" && password !== read("confirmPassword")) {
      setError("Passwords must match.");
      return;
    }

    setBusy(true);
    try {
      if (signup) {
        const firstName = read("firstName").trim();
        const lastName = read("lastName").trim();
        if (!firstName || !lastName) throw new Error("Enter your first and last name.");
        const result = await register(firstName, lastName, email, password);
        setAccount(result.account);
        setRecoveryCode(result.recoveryCode);
        setMode("sign-in");
      } else if (recovery) {
        await resetPassword(email, read("recoveryCode"), password);
        setMode("sign-in");
        setStatus("Password updated. Sign in with your new password.");
      } else {
        await signIn(email, password, fields.has("remember"));
        openDashboard();
      }
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Something went wrong. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="auth-shell">
      <section className="auth-scene" aria-label="SocialAgent AI authentication">
        <div className="space-scene" aria-hidden="true">
          <img className="space-scene__stage" src={stage} alt="" draggable={false} />
          <i className="space-scene__orbit" />
          <i className="space-scene__orbit space-scene__orbit--inner" />
          <div
            className="space-scene__hover"
            onPointerMove={moveScene}
            onPointerLeave={(event) => {
              const style = event.currentTarget.style;
              for (const property of ["--scene-x", "--scene-y", "--scene-tilt-x", "--scene-tilt-y"]) {
                style.removeProperty(property);
              }
            }}
          >
            <div className="space-scene__depth">
              <img className="space-scene__art" src={robot} alt="" draggable={false} />
            </div>
          </div>
        </div>
        <div className="auth-scene__reflection" aria-hidden="true" />
        <AmbientWave/>
        <article className={`auth-card ${signup || recovery || account ? "auth-card--expanded" : ""}`}>
          <header className="auth-brand">
            <div className="auth-brand__logo"><BrandMark /></div>
            <h1>SocialAgent <em>AI</em></h1>
            <p>Personal Autonomous Social Media Manager</p>
          </header>
          {account ? (
            <div className="auth-account">
              <h2>Welcome, {account.firstName}.</h2>
              <p>You’re signed in to your workspace.</p>
              {recoveryCode && (
                <div className="auth-recovery">
                  <p>Save this recovery code. It is shown once.</p>
                  <code>{recoveryCode}</code>
                </div>
              )}
              <button className="auth-submit" type="button" onClick={openDashboard}>Open dashboard</button>
              <button className="auth-link" type="button" onClick={async () => {
                try { await signOut(); } catch (failure) { setError(failure instanceof Error ? failure.message : "Sign-out failed."); return; }
                setAccount(null);
                setRecoveryCode("");
                changeMode("sign-in");
              }}>Sign out</button>
            </div>
          ) : (
            <>
              <form key={mode} className="auth-form" aria-label={action} onSubmit={submit}>
                {recovery && <p className="auth-note">Enter the recovery code you received when creating your account.</p>}
                {signup && (
                  <div className="auth-form__names">
                    <Field label="First Name" name="firstName" icon={UserRound} autoComplete="given-name" />
                    <Field label="Last Name" name="lastName" icon={UserRound} autoComplete="family-name" />
                  </div>
                )}
                <Field label="Email" name="email" icon={Mail} type="email" autoComplete="email" />
                {recovery && <Field label="Recovery code" name="recoveryCode" icon={KeyRound} autoComplete="off" />}
                <Field label={recovery ? "New password" : "Password"} name="password" icon={LockKeyhole} type="password" autoComplete={mode === "sign-in" ? "current-password" : "new-password"} minLength={mode === "sign-in" ? undefined : 8} />
                {(signup || recovery) && <Field label="Confirm Password" name="confirmPassword" icon={LockKeyhole} type="password" autoComplete="new-password" />}
                {mode === "sign-in" && (
                  <div className="auth-options">
                    <label><input type="checkbox" name="remember" /> Remember me</label>
                    <button type="button" className="auth-link" disabled={busy} onClick={() => changeMode("recovery")}>Forgot password?</button>
                  </div>
                )}
                {error && <p className="auth-message auth-message--error" role="alert">{error}</p>}
                {status && <p className="auth-message" role="status">{status}</p>}
                <button className="auth-submit" disabled={busy} type="submit">
                  <ArrowRightToLine aria-hidden="true" /> {busy ? "Please wait…" : action}
                </button>
              </form>
              <footer className="auth-footer">
                {mode === "sign-in" ? "Don't have an account? " : signup ? "Already have an account? " : ""}
                <button className="auth-link" type="button" disabled={busy} onClick={() => changeMode(mode === "sign-in" ? "sign-up" : "sign-in")}>
                  {mode === "sign-in" ? "Sign up" : recovery ? "Back to sign in" : "Sign in"}
                </button>
              </footer>
            </>
          )}
        </article>
      </section>
    </main>
  );
}
