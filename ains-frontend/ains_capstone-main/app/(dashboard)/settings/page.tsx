"use client";

import { Suspense, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import AutoRepliesSection from "./AutoRepliesSection";
import { http } from "@/lib/http";

type TabKey = "general" | "auto-replies";

type GsmStatus = {
  connected: boolean;
  signal?: string | null;
  port?: string | null;
  baud?: number | null;
  network?: string | null;
};

type AccountDetails = {
  email: string;
  full_name?: string | null;
};

// ✅ Outer component: only responsible for Suspense
export default function SettingsPage() {
  return (
    <Suspense fallback={<div className="p-8">Loading settings…</div>}>
      <SettingsInner />
    </Suspense>
  );
}

// ✅ Inner component: contains useSearchParams, useRouter, etc.
function SettingsInner() {
  const router = useRouter();
  const search = useSearchParams();
  const initial = (search.get("tab") as TabKey) || "general";
  const [tab, setTab] = useState<TabKey>(initial);

  useEffect(() => {
    const current = (search.get("tab") as TabKey) || "general";
    setTab(current);
  }, [search]);

  function selectTab(next: TabKey) {
    setTab(next);
    const qs = new URLSearchParams(Array.from(search.entries()));
    qs.set("tab", next);
    // ✅ fixed: use template string
    router.replace(`/settings?${qs.toString()}`);
  }

  return (
    <div className="flex flex-col gap-8 p-8 bg-white min-h-screen text-[#0C1D40]">
      <div>
        <h1 className="text-4xl font-extrabold tracking-wide uppercase">
          Settings
        </h1>
        <p className="mt-2 text-sm text-gray-600">
          Manage hardware and account settings
        </p>
      </div>

      <div className="border-b border-gray-200">
        <nav className="-mb-px flex gap-6">
          <TabItem active={tab === "general"} onClick={() => selectTab("general")}>
            General
          </TabItem>
          <TabItem
            active={tab === "auto-replies"}
            onClick={() => selectTab("auto-replies")}
          >
            Auto Replies
          </TabItem>
        </nav>
      </div>

      {tab === "general" ? <GeneralSettings /> : <AutoRepliesSection />}
    </div>
  );
}

function TabItem({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      onClick={onClick}
      className={`py-2 text-sm font-medium border-b-2 transition-colors ${
        active
          ? "border-[#E8B86D] text-[#0C1D40]"
          : "border-transparent text-gray-500 hover:text-[#0C1D40]"
      }`}
    >
      {children}
    </button>
  );
}

function GeneralSettings() {
  // GSM
  const [gsm, setGsm] = useState<GsmStatus | null>(null);
  const [testing, setTesting] = useState(false);

  // Account
  const [acctLoading, setAcctLoading] = useState(true);
  const [savingAcct, setSavingAcct] = useState(false);
  const [email, setEmail] = useState("");
  const [fullName, setFullName] = useState("");

  // Password
  const [savingPwd, setSavingPwd] = useState(false);
  const [currentPwd, setCurrentPwd] = useState("");
  const [newPwd, setNewPwd] = useState("");
  const [confirmPwd, setConfirmPwd] = useState("");

  async function refreshGsmStatus() {
    try {
      const data = await http.get("/settings/status");
      setGsm(data as GsmStatus);
    } catch {
      setGsm({
        connected: false,
        signal: "Unknown",
        port: "N/A",
        baud: undefined,
        network: "N/A",
      });
    }
  }

  useEffect(() => {
    refreshGsmStatus();
  }, []);

  useEffect(() => {
    (async () => {
      try {
        setAcctLoading(true);
        const data = (await http.get("/settings/account")) as AccountDetails;
        setEmail(data.email || "");
        setFullName((data.full_name as any) || "");
      } catch (e: any) {
        console.error(e);
      } finally {
        setAcctLoading(false);
      }
    })();
  }, []);

  async function handleTestConnection() {
    setTesting(true);
    try {
      const res = await http.post("/settings/test-connection", {});
      const ok = Boolean((res as any)?.ok);
      const msg =
        (res as any)?.message ||
        (ok ? "GSM module is connected." : "GSM module is NOT connected.");
      alert(msg);

      if ((res as any)?.status) setGsm((res as any).status as GsmStatus);
      else await refreshGsmStatus();
    } catch (e: any) {
      alert(e?.message || "Failed to connect to GSM modem.");
    } finally {
      setTesting(false);
    }
  }

  async function handleSaveAccount() {
    setSavingAcct(true);
    try {
      await http.post("/settings/account", {
        email,
        full_name: fullName || null,
      });
      alert("Account details saved.");
    } catch (e: any) {
      alert(e?.message || "Failed to save account details.");
    } finally {
      setSavingAcct(false);
    }
  }

  async function handleChangePassword() {
    if (!currentPwd || !newPwd) {
      alert("Please enter current password and new password.");
      return;
    }
    if (newPwd !== confirmPwd) {
      alert("New password and confirmation do not match.");
      return;
    }

    setSavingPwd(true);
    try {
      const res = await http.post("/settings/account/password", {
        current_password: currentPwd,
        new_password: newPwd,
      });
      alert((res as any)?.message || "Password updated.");

      setCurrentPwd("");
      setNewPwd("");
      setConfirmPwd("");
    } catch (e: any) {
      alert(e?.message || "Failed to change password.");
    } finally {
      setSavingPwd(false);
    }
  }

  const connectedText = gsm?.connected ? "Connected" : "Not Connected";
  const signalText = gsm?.signal ?? "Unknown";
  const portText = gsm?.port ?? "N/A";
  const baudText = gsm?.baud ?? 0;
  const networkText = gsm?.network ?? "N/A";

  return (
    <div className="grid gap-6 lg:grid-cols-2 items-start">
      {/* Account LEFT */}
      <Card className="rounded-2xl shadow-md">
        <CardHeader>
          <CardTitle>Account Settings</CardTitle>
          <CardDescription>Update your account email and password</CardDescription>
        </CardHeader>
        <CardContent className="space-y-6">
          <div className="space-y-4 rounded-xl border border-gray-200 p-4">
            <div className="space-y-2">
              <Label htmlFor="acct-email" className="text-[#0C1D40] font-medium">
                Email
              </Label>
              <Input
                id="acct-email"
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="h-11 rounded-lg border-gray-300 focus:ring-2 focus:ring-[#E8B86D]"
                disabled={acctLoading}
              />
            </div>

            <div className="space-y-2">
              <Label htmlFor="acct-name" className="text-[#0C1D40] font-medium">
                Full Name (optional)
              </Label>
              <Input
                id="acct-name"
                type="text"
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
                className="h-11 rounded-lg border-gray-300 focus:ring-2 focus:ring-[#E8B86D]"
                disabled={acctLoading}
              />
            </div>

            <Button
              className="w-full bg-[#E8B86D] hover:bg-[#d0a95f] text-[#0C1D40] font-semibold"
              disabled={savingAcct || acctLoading}
              onClick={handleSaveAccount}
            >
              {savingAcct ? "Saving..." : "Save Account Details"}
            </Button>
          </div>

          <div className="space-y-4 rounded-xl border border-gray-200 p-4">
            <p className="font-semibold text-[#0C1D40]">Change Password</p>

            <div className="space-y-2">
              <Label htmlFor="cur-pwd">Current Password</Label>
              <Input
                id="cur-pwd"
                type="password"
                value={currentPwd}
                onChange={(e) => setCurrentPwd(e.target.value)}
                className="h-11 rounded-lg border-gray-300 focus:ring-2 focus:ring-[#E8B86D]"
              />
            </div>

            <div className="space-y-2">
              <Label htmlFor="new-pwd">New Password</Label>
              <Input
                id="new-pwd"
                type="password"
                value={newPwd}
                onChange={(e) => setNewPwd(e.target.value)}
                className="h-11 rounded-lg border-gray-300 focus:ring-2 focus:ring-[#E8B86D]"
              />
            </div>

            <div className="space-y-2">
              <Label htmlFor="conf-pwd">Confirm New Password</Label>
              <Input
                id="conf-pwd"
                type="password"
                value={confirmPwd}
                onChange={(e) => setConfirmPwd(e.target.value)}
                className="h-11 rounded-lg border-gray-300 focus:ring-2 focus:ring-[#E8B86D]"
              />
            </div>

            <Button
              className="w-full bg-[#0C1D40] hover:bg-[#091631] text-white font-semibold"
              disabled={savingPwd}
              onClick={handleChangePassword}
            >
              {savingPwd ? "Updating..." : "Update Password"}
            </Button>
          </div>
        </CardContent>
      </Card>

      {/* GSM RIGHT */}
      <Card className="rounded-2xl shadow-md bg-[#0C1D40] text-white border-none h-fit">
        <CardHeader>
          <CardTitle className="text-[#E8B86D]">GSM Module Connection</CardTitle>
          <CardDescription className="text-gray-300">
            Hardware connection status
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex items-center justify-between rounded-xl border border-white/10 p-4 bg-white/5">
            <div>
              <p className="font-semibold">{connectedText}</p>
              <p className="text-sm text-gray-300">
                Signal strength: {signalText}
              </p>
            </div>
            <Button
              variant="outline"
              size="sm"
              disabled={testing}
              onClick={handleTestConnection}
              className="border-white/30 text-white bg-transparent hover:bg-transparent hover:text-white active:scale-95"
            >
              {testing ? "Testing..." : "Test Connection"}
            </Button>
          </div>

          <div className="space-y-2 text-sm">
            <div className="flex justify-between">
              <span className="text-gray-300">Port:</span>
              <span className="font-semibold">{portText}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-gray-300">Baud Rate:</span>
              <span className="font-semibold">
                {baudText ? baudText : "Unknown"}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-gray-300">Network:</span>
              <span className="font-semibold">{networkText}</span>
            </div>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
