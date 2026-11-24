"use client";
import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { tokenStore } from "@/lib/api";

/** Landing page after 'Continue with Google': the backend passes the session token in the URL fragment. */
export default function GoogleCallbackPage() {
  const router = useRouter();
  useEffect(() => {
    const token = new URLSearchParams(window.location.hash.slice(1)).get("token");
    if (token) {
      tokenStore.set(token);
      window.history.replaceState(null, "", "/auth/callback"); // drop the token from the address bar/history
      router.replace("/dashboard");
    } else {
      router.replace("/login?error=" + encodeURIComponent("Google sign-in failed. Please try again."));
    }
  }, [router]);
  return <p style={{ padding: 24, fontFamily: "sans-serif" }}>Signing you in…</p>;
}
