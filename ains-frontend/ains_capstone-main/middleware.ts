// middleware.ts
import { NextRequest, NextResponse } from "next/server";

const API_BASE = process.env.NEXT_PUBLIC_SMS_API;
const API_KEY = process.env.NEXT_PUBLIC_SMS_API_KEY;

async function checkSession(req: NextRequest) {
  const cookieHeader = req.headers.get("cookie") || "";

  // quick reject if cookie not present
  if (!cookieHeader.includes("ains_session=")) return null;
  if (!API_BASE || !API_KEY) return null;

  try {
    const res = await fetch(`${API_BASE}/auth/me`, {
      method: "GET",
      headers: {
        "X-API-Key": API_KEY,
        cookie: cookieHeader, // forward cookie to backend
      },
      cache: "no-store",
    });

    if (!res.ok) return null;

    // If backend returns JSON, parse it. If it fails, treat as invalid session.
    try {
      return await res.json(); // { ok, email, role }
    } catch {
      return null;
    }
  } catch {
    // ✅ IMPORTANT: never throw from middleware
    return null;
  }
}

export async function middleware(req: NextRequest) {
  const { pathname } = req.nextUrl;

  // Allow these without login
  if (
    pathname.startsWith("/login") ||
    pathname.startsWith("/signup") ||
    pathname.startsWith("/_next") ||
    pathname.startsWith("/favicon")
  ) {
    return NextResponse.next();
  }

  const protectedPaths = [
    "/dashboard",
    "/contacts",
    "/messaging",
    "/reports",
    "/settings",
    "/admin",
  ];

  const isProtected = protectedPaths.some(
    (p) => pathname === p || pathname.startsWith(p + "/")
  );

  if (!isProtected) return NextResponse.next();

  const me = await checkSession(req);

  if (!me) {
    const url = req.nextUrl.clone();
    url.pathname = "/login";
    url.searchParams.set("next", pathname); // optional but useful
    return NextResponse.redirect(url);
  }

  // admin-only guard
  if (pathname.startsWith("/admin") && (me as any).role !== "admin") {
    const url = req.nextUrl.clone();
    url.pathname = "/dashboard";
    return NextResponse.redirect(url);
  }

  return NextResponse.next();
}

export const config = {
  matcher: [
    "/dashboard/:path*",
    "/contacts/:path*",
    "/messaging/:path*",
    "/reports/:path*",
    "/settings/:path*",
    "/admin/:path*",
  ],
};
