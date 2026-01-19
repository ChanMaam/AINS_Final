"use client";

import { useEffect, useState } from "react";
import { Download } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Inter, Anton } from "next/font/google";
import { http } from "@/lib/http";

const inter = Inter({ subsets: ["latin"], weight: ["400", "500", "600", "700"] });
const anton = Anton({ subsets: ["latin"], weight: ["400"] });

type ReportSummary = {
  totalSent: number;
  deliveryRate: number;
  autoReplyRate: number;
  failedCount: number;
};

type FailedLog = {
  id: number;
  clientId: string;
  channel: string;
  email: string;
  phone: string;
  message: string;
  reason: string;
  timestamp: string;
};

type MessageLog = {
  id: number;
  clientId: string;
  channel: string;
  email?: string | null;
  phone?: string | null;
  message: string;
  status?: string | null;
  reason?: string | null;
  timestamp: string;
};

type RetryResult = {
  ok: boolean;
  retriedFromId: number;
  newLogId: number;
  channel: string;
  error?: string | null;
};

export default function ReportsPage() {
  const [summary, setSummary] = useState<ReportSummary | null>(null);
  const [failed, setFailed] = useState<FailedLog[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [retryingId, setRetryingId] = useState<number | null>(null);
  const [clearingFailed, setClearingFailed] = useState(false);

  const loadReports = async () => {
    const [summaryRes, failedRes] = await Promise.all([
      http.get("/reports/summary"),
      http.get("/reports/failed"),
    ]);

    setSummary(summaryRes as ReportSummary);
    setFailed(Array.isArray(failedRes) ? (failedRes as FailedLog[]) : []);
  };

  useEffect(() => {
    let mounted = true;

    (async () => {
      try {
        setLoading(true);
        setError(null);
        await loadReports();
      } catch (e: any) {
        if (!mounted) return;
        setError(e?.message || "Failed to load reports");
      } finally {
        if (mounted) setLoading(false);
      }
    })();

    return () => {
      mounted = false;
    };
  }, []);

  // ✅ Export ALL logs as CSV
  const handleExportCsv = async () => {
    try {
      const data = await http.get("/reports/logs?limit=2000");
      const logs: MessageLog[] = Array.isArray(data) ? (data as MessageLog[]) : [];

      if (!logs.length) {
        alert("No message logs to export yet.");
        return;
      }

      const headers = [
        "ID",
        "Client ID",
        "Channel",
        "Email",
        "Phone",
        "Message",
        "Status",
        "Reason",
        "Timestamp",
      ];

      const escape = (v: any) => {
        const s = String(v ?? "");
        if (/[",\n]/.test(s)) return `"${s.replace(/"/g, '""')}"`;
        return s;
      };

      const lines = [
        headers.join(","),
        ...logs.map((row) =>
          [
            escape(row.id),
            escape(row.clientId),
            escape(row.channel),
            escape(row.email),
            escape(row.phone),
            escape(row.message),
            escape(row.status),
            escape(row.reason),
            escape(row.timestamp),
          ].join(",")
        ),
      ];

      const csv = lines.join("\n");
      const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `ains_message_logs_${new Date()
        .toISOString()
        .slice(0, 10)}.csv`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e: any) {
      alert(e?.message || "Failed to export logs");
    }
  };

  // ✅ export chart report as HTML
  const handleExportChartReport = async () => {
    try {
      let s = summary;

      if (!s) {
        const res = (await http.get("/reports/summary")) as ReportSummary;
        s = res;
      }

      if (!s) {
        alert("No summary data available yet.");
        return;
      }

      const totalSent = s.totalSent ?? 0;
      const deliveryRate = s.deliveryRate ?? 0;
      const autoReplyRate = s.autoReplyRate ?? 0;
      const failedCount = s.failedCount ?? 0;

      const safeDelivery = Math.max(0, Math.min(100, deliveryRate));
      const safeAuto = Math.max(0, Math.min(100, autoReplyRate));

      const today = new Date();
      const dateStr = today.toLocaleDateString(undefined, {
        year: "numeric",
        month: "long",
        day: "numeric",
      });

      const html = `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>AINS Messaging Report</title>
  <style>
    body {
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: #f5f7fb;
      color: #0c1d40;
      padding: 32px;
    }
    h1 {
      font-size: 28px;
      margin-bottom: 4px;
      text-transform: uppercase;
      letter-spacing: 0.06em;
    }
    .subtitle {
      font-size: 14px;
      color: #4b5563;
      margin-bottom: 24px;
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 20px;
      margin-top: 12px;
    }
    .card {
      background: #0c1d40;
      color: #f9fafb;
      border-radius: 18px;
      padding: 18px 20px;
      box-shadow: 0 12px 30px rgba(15, 23, 42, 0.35);
    }
    .card-title {
      font-size: 13px;
      font-weight: 600;
      color: #e8b86d;
      margin-bottom: 10px;
    }
    .big-number {
      font-size: 26px;
      font-weight: 800;
      margin-bottom: 12px;
    }
    .muted {
      font-size: 12px;
      color: #cbd5f5;
    }
    .bar {
      width: 100%;
      height: 14px;
      border-radius: 9999px;
      background: rgba(255,255,255,0.06);
      overflow: hidden;
      margin-bottom: 6px;
      border: 1px solid rgba(255,255,255,0.12);
    }
    .bar-fill {
      height: 100%;
      background: linear-gradient(90deg, #e8b86d, #f9d686);
      border-radius: inherit;
    }
    .footer {
      margin-top: 26px;
      font-size: 11px;
      color: #6b7280;
    }
  </style>
</head>
<body>
  <h1>AINS Messaging Report</h1>
  <div class="subtitle">Generated on ${dateStr}</div>

  <div class="grid">
    <div class="card">
      <div class="card-title">Total Sent (This Month)</div>
      <div class="big-number">${totalSent.toLocaleString()}</div>
      <div class="muted">All channels combined</div>
    </div>

    <div class="card">
      <div class="card-title">Delivery Rate</div>
      <div class="bar">
        <div class="bar-fill" style="width: ${safeDelivery}%;"></div>
      </div>
      <div class="big-number">${deliveryRate.toFixed(1)}%</div>
      <div class="muted">Of all messages sent this month</div>
    </div>

    <div class="card">
      <div class="card-title">Auto-Reply Rate</div>
      <div class="bar">
        <div class="bar-fill" style="width: ${safeAuto}%;"></div>
      </div>
      <div class="big-number">${autoReplyRate.toFixed(1)}%</div>
      <div class="muted">Of all received client messages</div>
    </div>

    <div class="card">
      <div class="card-title">Failed / Undelivered</div>
      <div class="big-number">${failedCount.toLocaleString()}</div>
      <div class="muted">Messages requiring attention</div>
    </div>
  </div>

  <div class="footer">
    AINS – Automated Inquiry and Notification System · Parole and Probation Administration, Misamis Oriental
  </div>
</body>
</html>`;

      const blob = new Blob([html], { type: "text/html;charset=utf-8;" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `ains_chart_report_${new Date()
        .toISOString()
        .slice(0, 10)}.html`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e: any) {
      alert(e?.message || "Failed to export chart report");
    }
  };

  const handleRetry = async (id: number) => {
    if (!id) return;

    const ok = confirm("Retry sending this message now?");
    if (!ok) return;

    try {
      setRetryingId(id);
      const res = (await http.post(`/reports/retry/${id}`, {})) as RetryResult;

      if (res?.ok) {
        alert(`✅ Retried successfully!\nNew Log ID: ${res.newLogId}`);
      } else {
        alert(`⚠ Retry failed.\n${res?.error || "Unknown error"}`);
      }

      await loadReports();
    } catch (e: any) {
      alert(e?.message || "Retry failed");
    } finally {
      setRetryingId(null);
    }
  };

  const handleClearFailed = async () => {
    if (!failed.length) {
      alert("No failed messages to clear.");
      return;
    }

    const ok = confirm(
      "Mark all failed messages as resolved and clear them from this list?"
    );
    if (!ok) return;

    try {
      setClearingFailed(true);
      await http.delete("/reports/failed");
      await loadReports();
    } catch (e: any) {
      alert(e?.message || "Failed to clear failed messages.");
    } finally {
      setClearingFailed(false);
    }
  };

  const totalSentDisplay =
    summary?.totalSent != null
      ? summary.totalSent.toLocaleString()
      : loading
      ? "—"
      : "0";

  const deliveryRateDisplay =
    summary?.deliveryRate != null
      ? `${summary.deliveryRate.toFixed(1)}%`
      : loading
      ? "—"
      : "0%";

  const autoReplyRateDisplay =
    summary?.autoReplyRate != null
      ? `${summary.autoReplyRate.toFixed(1)}%`
      : loading
      ? "—"
      : "0%";

  const failedCountDisplay =
    summary?.failedCount != null
      ? summary.failedCount.toLocaleString()
      : loading
      ? "—"
      : "0";

  return (
    <div
      className={`flex flex-col gap-8 p-8 bg-white min-h-screen text-[#0C1D40] ${inter.className}`}
    >
      {/* Header */}
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <div>
          <h1
            className={`text-4xl font-extrabold tracking-wide uppercase ${anton.className}`}
          >
            Reports
          </h1>
          <p className="mt-2 text-sm text-gray-600">
            Analytics and message delivery logs
          </p>
        </div>

        <div className="flex gap-3">
          <Button
            onClick={handleExportChartReport}
            className="gap-2 bg-[#0C1D40] hover:bg-[#091631] text-white font-semibold"
            disabled={loading}
          >
            <Download className="h-4 w-4" />
            Download Chart Report
          </Button>

          <Button
            onClick={handleExportCsv}
            className="gap-2 bg-[#E8B86D] hover:bg-[#d0a95f] text-[#0C1D40] font-semibold"
            disabled={loading}
          >
            <Download className="h-4 w-4" />
            Export CSV
          </Button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
          {error}
        </div>
      )}

      {/* Summary Stats */}
      <div className="grid gap-6 md:grid-cols-4">
        <Card className="rounded-2xl shadow-md bg-[#0C1D40] text-white border-none">
          <CardHeader className="pb-2">
            <CardTitle className="text-sm font-semibold text-[#E8B86D]">
              Total Sent (This Month)
            </CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-3xl font-extrabold">{totalSentDisplay}</div>
            <p className="text-xs mt-1 text-green-400">
              {summary ? "+ compared to last month" : "\u00A0"}
            </p>
          </CardContent>
        </Card>

        <Card className="rounded-2xl shadow-md bg-[#0C1D40] text-white border-none">
          <CardHeader className="pb-2">
            <CardTitle className="text-sm font-semibold text-[#E8B86D]">
              Delivery Rate
            </CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-3xl font-extrabold">
              {deliveryRateDisplay}
            </div>
            <p className="text-xs mt-1 text-green-400">
              {summary ? "of all messages this month" : "\u00A0"}
            </p>
          </CardContent>
        </Card>

        <Card className="rounded-2xl shadow-md bg-[#0C1D40] text-white border-none">
          <CardHeader className="pb-2">
            <CardTitle className="text-sm font-semibold text-[#E8B86D]">
              Auto-Reply Rate
            </CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-3xl font-extrabold">
              {autoReplyRateDisplay}
            </div>
            <p className="text-xs mt-1 text-gray-300">Of received messages</p>
          </CardContent>
        </Card>

        <Card className="rounded-2xl shadow-md bg-[#0C1D40] text-white border-none">
          <CardHeader className="pb-2">
            <CardTitle className="text-sm font-semibold text-[#E8B86D]">
              Failed Messages
            </CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-3xl font-extrabold">
              {failedCountDisplay}
            </div>
            <p className="text-xs mt-1 text-red-400">Requires attention</p>
          </CardContent>
        </Card>
      </div>

      {/* Failed Messages Log */}
      <Card className="rounded-2xl shadow-md">
        <CardHeader className="flex items-center justify-between gap-3">
          <CardTitle className={`${anton.className} text-lg`}>
            Failed Message Logs
          </CardTitle>

          <Button
            type="button"
            variant="outline"
            onClick={handleClearFailed}
            disabled={loading || clearingFailed || failed.length === 0}
            className="border-red-500 text-red-600 hover:bg-red-50 hover:text-red-700"
          >
            {clearingFailed ? "Clearing..." : "Clear Failed"}
          </Button>
        </CardHeader>

        <CardContent>
          <div className="rounded-xl overflow-hidden border border-gray-200">
            <Table>
              <TableHeader>
                <TableRow className="bg-[#0C1D40] hover:bg-[#0C1D40]">
                  <TableHead className="text-white text-sm font-semibold">
                    Client ID
                  </TableHead>
                  <TableHead className="text-white text-sm font-semibold">
                    Message
                  </TableHead>
                  <TableHead className="text-white text-sm font-semibold">
                    Failure Reason
                  </TableHead>
                  <TableHead className="text-white text-sm font-semibold">
                    Timestamp
                  </TableHead>
                  <TableHead className="text-white text-sm font-semibold text-right">
                    Action
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {loading && (
                  <TableRow>
                    <TableCell
                      colSpan={5}
                      className="py-6 text-center text-gray-500"
                    >
                      Loading failed messages…
                    </TableCell>
                  </TableRow>
                )}

                {!loading && failed.length === 0 && !error && (
                  <TableRow>
                    <TableCell
                      colSpan={5}
                      className="py-6 text-center text-gray-500"
                    >
                      No failed messages recorded yet.
                    </TableCell>
                  </TableRow>
                )}

                {!loading &&
                  failed.map((msg) => (
                    <TableRow key={msg.id} className="hover:bg-gray-50">
                      <TableCell className="font-semibold text-[#0C1D40]">
                        {msg.clientId || "—"}
                      </TableCell>
                      <TableCell className="max-w-xs truncate text-gray-700">
                        {msg.message}
                      </TableCell>
                      <TableCell>
                        <span className="inline-flex items-center rounded-full bg-red-100 px-2 py-1 text-xs font-semibold text-red-700">
                          {msg.reason}
                        </span>
                      </TableCell>
                      <TableCell className="text-gray-600">
                        {msg.timestamp}
                      </TableCell>
                      <TableCell className="text-right">
                        <Button
                          variant="ghost"
                          size="sm"
                          className="text-[#0C1D40] hover:text-[#E8B86D]"
                          onClick={() => handleRetry(msg.id)}
                          disabled={retryingId === msg.id}
                        >
                          {retryingId === msg.id ? "Retrying..." : "Retry"}
                        </Button>
                      </TableCell>
                    </TableRow>
                  ))}
              </TableBody>
            </Table>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
