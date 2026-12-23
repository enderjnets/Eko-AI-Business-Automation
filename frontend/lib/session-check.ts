import type { NextRequest } from "next/server";

/**
 * True when the request carries a valid dashboard session. The backend decides:
 * an Origin header alone proves nothing, because any script can send one.
 */
export async function isSignedIn(req: NextRequest): Promise<boolean> {
  const authorization = req.headers.get("authorization");
  if (!authorization) return false;
  const backend = process.env.INTERNAL_API_URL || "http://eko-backend:8000";
  try {
    const res = await fetch(`${backend}/api/v1/auth/me`, {
      headers: { Authorization: authorization },
      cache: "no-store",
      signal: AbortSignal.timeout(8000),
    });
    return res.ok;
  } catch {
    return false;
  }
}
