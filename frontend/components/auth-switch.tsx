"use client";

import { useEffect, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { Building2, Lock, Mail, User } from "lucide-react";
import { api, tokenStore } from "@/lib/api";
import type { AuthResponse } from "@/lib/types";

export default function AuthSwitch() {
  const router = useRouter();
  const [isSignUp, setIsSignUp] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fullName, setFullName] = useState("");
  const [org, setOrg] = useState("");

  const [googleEnabled, setGoogleEnabled] = useState(false);

  useEffect(() => {
    if (tokenStore.get()) { router.replace("/dashboard"); return; }
    const e = new URLSearchParams(window.location.search).get("error");
    if (e) setError(e);
    api.get<{ google: boolean }>("/auth/providers").then((p) => setGoogleEnabled(p.google)).catch(() => {});
  }, [router]);

  const googleButton = googleEnabled ? (
    <>
      <a className="google-btn" href="/api/auth/google/start">
        <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden>
          <path fill="#EA4335" d="M24 9.5c3.5 0 6.6 1.2 9.1 3.6l6.8-6.8C35.8 2.4 30.3 0 24 0 14.6 0 6.5 5.4 2.6 13.2l7.9 6.1C12.4 13.6 17.7 9.5 24 9.5z" />
          <path fill="#4285F4" d="M46.5 24.5c0-1.6-.1-3.1-.4-4.5H24v9h12.7c-.6 3-2.3 5.5-4.8 7.2l7.5 5.8c4.4-4.1 7.1-10.1 7.1-17.5z" />
          <path fill="#FBBC05" d="M10.5 28.7A14.5 14.5 0 0 1 9.5 24c0-1.6.3-3.2.8-4.7l-7.9-6.1A24 24 0 0 0 0 24c0 3.9.9 7.5 2.6 10.8l7.9-6.1z" />
          <path fill="#34A853" d="M24 48c6.5 0 11.9-2.1 15.9-5.8l-7.5-5.8c-2.1 1.4-4.9 2.3-8.4 2.3-6.3 0-11.6-4.1-13.5-9.8l-7.9 6.1C6.5 42.6 14.6 48 24 48z" />
        </svg>
        Continue with Google
      </a>
      <p className="google-note">Signs you in and connects your Gmail inbox (read-only).</p>
    </>
  ) : null;

  function switchMode(signUp: boolean) {
    setIsSignUp(signUp);
    setError(null);
    setPassword("");
  }

  async function submit(e: FormEvent<HTMLFormElement>, mode: "login" | "register") {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r =
        mode === "login"
          ? await api.post<AuthResponse>("/auth/login", { email, password })
          : await api.post<AuthResponse>("/auth/register", {
              email,
              password,
              full_name: fullName,
              organization_name: org,
            });
      tokenStore.set(r.access_token);
      router.replace("/dashboard");
    } catch (err) {
      setError(err instanceof Error ? err.message : mode === "login" ? "Sign in failed" : "Sign up failed");
      setBusy(false);
    }
  }

  return (
    <div className="auth-switch">
      <style>{`

        .auth-switch,
        .auth-switch * {
          box-sizing: border-box;
        }

        .auth-switch {
          font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
          background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
          min-height: 100vh;
          width: 100%;
          display: flex;
          justify-content: center;
          align-items: center;
          padding: 20px;
        }

        .auth-switch .container {
          position: relative;
          width: 100%;
          max-width: 900px;
          height: 550px;
          background: white;
          border-radius: 20px;
          box-shadow: 0 25px 50px rgba(0, 0, 0, 0.2);
          overflow: hidden;
        }

        .auth-switch .forms-container {
          position: absolute;
          width: 100%;
          height: 100%;
          top: 0;
          left: 0;
        }

        .auth-switch .signin-signup {
          position: absolute;
          top: 50%;
          transform: translate(-50%, -50%);
          left: 75%;
          width: 50%;
          transition: 1s 0.7s ease-in-out;
          display: grid;
          grid-template-columns: 1fr;
          z-index: 5;
        }

        .auth-switch form {
          display: flex;
          align-items: center;
          justify-content: center;
          flex-direction: column;
          padding: 0 5rem;
          transition: all 0.2s 0.7s;
          overflow: hidden;
          grid-column: 1 / 2;
          grid-row: 1 / 2;
        }

        .auth-switch form.sign-up-form {
          opacity: 0;
          z-index: 1;
        }

        .auth-switch form.sign-in-form {
          z-index: 2;
        }

        .auth-switch .title {
          font-size: 2.2rem;
          color: #444;
          margin-bottom: 10px;
          font-weight: 700;
        }

        .auth-switch .input-field {
          max-width: 380px;
          width: 100%;
          background-color: #f0f0f0;
          margin: 10px 0;
          height: 55px;
          border-radius: 55px;
          display: grid;
          grid-template-columns: 15% 85%;
          padding: 0 0.4rem;
          position: relative;
          transition: 0.3s;
        }

        .auth-switch .input-field:focus-within {
          background-color: #e8e8e8;
          box-shadow: 0 0 0 2px #667eea;
        }

        .auth-switch .input-field i {
          text-align: center;
          line-height: 55px;
          color: #666;
          transition: 0.5s;
          font-size: 1.1rem;
        }

        .auth-switch .input-field input {
          background: none;
          outline: none;
          border: none;
          line-height: 1;
          font-weight: 500;
          font-size: 1rem;
          color: #333;
          width: 100%;
        }

        .auth-switch .input-field input::placeholder {
          color: #aaa;
          font-weight: 400;
        }

        .auth-switch .btn {
          width: 150px;
          background-color: #667eea;
          border: none;
          outline: none;
          height: 49px;
          border-radius: 49px;
          color: #fff;
          text-transform: uppercase;
          font-weight: 600;
          margin: 10px 0;
          cursor: pointer;
          transition: 0.5s;
          font-size: 0.9rem;
        }

        .auth-switch .btn:hover {
          background-color: #5568d3;
          transform: translateY(-2px);
          box-shadow: 0 5px 15px rgba(102, 126, 234, 0.4);
        }

        .auth-switch .panels-container {
          position: absolute;
          height: 100%;
          width: 100%;
          top: 0;
          left: 0;
          display: grid;
          grid-template-columns: repeat(2, 1fr);
        }

        .auth-switch .panel {
          display: flex;
          flex-direction: column;
          align-items: flex-end;
          justify-content: space-around;
          text-align: center;
          z-index: 6;
        }

        .auth-switch .left-panel {
          pointer-events: all;
          padding: 3rem 17% 2rem 12%;
        }

        .auth-switch .right-panel {
          pointer-events: none;
          padding: 3rem 12% 2rem 17%;
        }

        .auth-switch .panel .content {
          color: #fff;
          transition: transform 0.9s ease-in-out;
          transition-delay: 0.6s;
        }

        .auth-switch .panel h3 {
          font-weight: 600;
          line-height: 1;
          font-size: 1.5rem;
          margin-bottom: 10px;
        }

        .auth-switch .panel p {
          font-size: 0.95rem;
          padding: 0.7rem 0;
        }

        .auth-switch .btn.transparent {
          margin: 0;
          background: none;
          border: 2px solid #fff;
          width: 130px;
          height: 41px;
          font-weight: 600;
          font-size: 0.8rem;
        }

        .auth-switch .btn.transparent:hover {
          background: rgba(255, 255, 255, 0.1);
          transform: translateY(-2px);
        }

        .auth-switch .right-panel .content {
          transform: translateX(800px);
        }

        .auth-switch .container.sign-up-mode:before {
          transform: translate(100%, -50%);
          right: 52%;
        }

        .auth-switch .container.sign-up-mode .left-panel .content {
          transform: translateX(-800px);
        }

        .auth-switch .container.sign-up-mode .signin-signup {
          left: 25%;
        }

        .auth-switch .container.sign-up-mode form.sign-up-form {
          opacity: 1;
          z-index: 2;
        }

        .auth-switch .container.sign-up-mode form.sign-in-form {
          opacity: 0;
          z-index: 1;
        }

        .auth-switch .container.sign-up-mode .right-panel .content {
          transform: translateX(0%);
        }

        .auth-switch .container.sign-up-mode .left-panel {
          pointer-events: none;
        }

        .auth-switch .container.sign-up-mode .right-panel {
          pointer-events: all;
        }

        .auth-switch .container:before {
          content: "";
          position: absolute;
          height: 2000px;
          width: 2000px;
          top: -10%;
          right: 48%;
          transform: translateY(-50%);
          background: linear-gradient(-45deg, #667eea 0%, #764ba2 100%);
          transition: 1.8s ease-in-out;
          border-radius: 50%;
          z-index: 6;
        }

        .auth-switch .social-text {
          padding: 0.7rem 0;
          font-size: 1rem;
          color: #666;
        }

        .auth-switch .social-media {
          display: flex;
          justify-content: center;
          gap: 15px;
        }

        .auth-switch .social-icon {
          height: 46px;
          width: 46px;
          display: flex;
          justify-content: center;
          align-items: center;
          border: 1px solid #ddd;
          border-radius: 50%;
          color: #667eea;
          font-size: 1.2rem;
          transition: 0.3s;
          cursor: pointer;
        }

        .auth-switch .social-icon:hover {
          border-color: #764ba2;
          transform: translateY(-3px);
          box-shadow: 0 5px 15px rgba(0, 0, 0, 0.1);
        }

        .auth-switch .social-icon svg {
          transition: 0.3s;
        }

        @media (max-width: 870px) {
          .auth-switch .container {
            min-height: 800px;
            height: 100vh;
          }
          .auth-switch .signin-signup {
            width: 100%;
            top: 95%;
            transform: translate(-50%, -100%);
            transition: 1s 0.8s ease-in-out;
          }
          .auth-switch .signin-signup,
          .auth-switch .container.sign-up-mode .signin-signup {
            left: 50%;
          }
          .auth-switch .panels-container {
            grid-template-columns: 1fr;
            grid-template-rows: 1fr 2fr 1fr;
          }
          .auth-switch .panel {
            flex-direction: row;
            justify-content: space-around;
            align-items: center;
            padding: 2.5rem 8%;
            grid-column: 1 / 2;
          }
          .auth-switch .right-panel {
            grid-row: 3 / 4;
          }
          .auth-switch .left-panel {
            grid-row: 1 / 2;
          }
          .auth-switch .panel .content {
            padding-right: 15%;
            transition: transform 0.9s ease-in-out;
            transition-delay: 0.8s;
          }
          .auth-switch .panel h3 {
            font-size: 1.2rem;
          }
          .auth-switch .panel p {
            font-size: 0.7rem;
            padding: 0.5rem 0;
          }
          .auth-switch .btn.transparent {
            width: 110px;
            height: 35px;
            font-size: 0.7rem;
          }
          .auth-switch .container:before {
            width: 1500px;
            height: 1500px;
            transform: translateX(-50%);
            left: 30%;
            bottom: 68%;
            right: initial;
            top: initial;
            transition: 2s ease-in-out;
          }
          .auth-switch .container.sign-up-mode:before {
            transform: translate(-50%, 100%);
            bottom: 32%;
            right: initial;
          }
          .auth-switch .container.sign-up-mode .left-panel .content {
            transform: translateY(-300px);
          }
          .auth-switch .container.sign-up-mode .right-panel .content {
            transform: translateY(0px);
          }
          .auth-switch .right-panel .content {
            transform: translateY(300px);
          }
          .auth-switch .container.sign-up-mode .signin-signup {
            top: 5%;
            transform: translate(-50%, 0);
          }
        }

        @media (max-width: 570px) {
          .auth-switch form {
            padding: 0 1.5rem;
          }
          .auth-switch .panel .content {
            padding: 0.5rem 1rem;
          }
        }
      
        .auth-switch .input-field i { display: flex; align-items: center; justify-content: center; line-height: 1; }
        .auth-switch .input-field i svg { width: 18px; height: 18px; }
        .auth-switch .form-error { color: #c0392b; font-size: 0.85rem; max-width: 380px; width: 100%; text-align: center; margin: 2px 0; }
        .auth-switch .btn:disabled { opacity: 0.6; cursor: not-allowed; transform: none; box-shadow: none; }
        .auth-switch .btn.solid { display: inline-block; }
        .auth-switch .google-btn { display: inline-flex; align-items: center; justify-content: center; gap: 10px; width: 100%; max-width: 380px; height: 49px; margin-top: 10px; border: 1px solid #d0d5dd; border-radius: 49px; background: #fff; color: #333; font-weight: 600; font-size: 0.95rem; text-decoration: none; }
        .auth-switch .google-btn:hover { background: #f6f7f9; }
        .auth-switch .google-note { color: #666; font-size: 0.8rem; margin-top: 6px; }
      `}</style>

      <div className={isSignUp ? "container sign-up-mode" : "container"}>
        <div className="forms-container">
          <div className="signin-signup">
            <form className="sign-in-form" onSubmit={(e) => submit(e, "login")} inert={isSignUp}>
              <h2 className="title">Sign in</h2>
              <div className="input-field">
                <i><Mail aria-hidden /></i>
                <input type="email" placeholder="Email" aria-label="Email" required autoComplete="email"
                  value={email} onChange={(e) => setEmail(e.target.value)} />
              </div>
              <div className="input-field">
                <i><Lock aria-hidden /></i>
                <input type="password" placeholder="Password" aria-label="Password" required autoComplete="current-password"
                  value={password} onChange={(e) => setPassword(e.target.value)} />
              </div>
              {!isSignUp && error && <p className="form-error" role="alert">{error}</p>}
              <button type="submit" className="btn solid" disabled={busy}>{busy && !isSignUp ? "Signing in…" : "Login"}</button>
              {googleButton}
            </form>

            <form className="sign-up-form" onSubmit={(e) => submit(e, "register")} inert={!isSignUp}>
              <h2 className="title">Sign up</h2>
              <div className="input-field">
                <i><User aria-hidden /></i>
                <input type="text" placeholder="Full name" aria-label="Full name" required autoComplete="name"
                  value={fullName} onChange={(e) => setFullName(e.target.value)} />
              </div>
              <div className="input-field">
                <i><Building2 aria-hidden /></i>
                <input type="text" placeholder="Organization name" aria-label="Organization name" required autoComplete="organization"
                  value={org} onChange={(e) => setOrg(e.target.value)} />
              </div>
              <div className="input-field">
                <i><Mail aria-hidden /></i>
                <input type="email" placeholder="Email" aria-label="Email" required autoComplete="email"
                  value={email} onChange={(e) => setEmail(e.target.value)} />
              </div>
              <div className="input-field">
                <i><Lock aria-hidden /></i>
                <input type="password" placeholder="Password (min 8 characters)" aria-label="Password" required minLength={8} autoComplete="new-password"
                  value={password} onChange={(e) => setPassword(e.target.value)} />
              </div>
              {isSignUp && error && <p className="form-error" role="alert">{error}</p>}
              <button type="submit" className="btn" disabled={busy}>{busy && isSignUp ? "Creating…" : "Sign up"}</button>
              {googleButton}
            </form>
          </div>
        </div>

        <div className="panels-container">
          <div className="panel left-panel">
            <div className="content">
              <h3>New here?</h3>
              <p>Create your organization and start posting loads to Truckstop automatically from your inbox.</p>
              <button type="button" className="btn transparent" onClick={() => switchMode(true)}>Sign up</button>
            </div>
          </div>

          <div className="panel right-panel">
            <div className="content">
              <h3>One of us?</h3>
              <p>Welcome back! Sign in to continue to your freight dashboard.</p>
              <button type="button" className="btn transparent" onClick={() => switchMode(false)}>Sign in</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
