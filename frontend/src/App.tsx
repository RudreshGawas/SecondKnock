import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  Activity, ArrowDown, ArrowLeft, ArrowUpRight, BarChart3, BellRing, Bot, Check, ChevronDown,
  CircleHelp, Clock3, Download, Headset, MessageCircle, PackageCheck, PhoneCall, Search,
  Send, ShieldCheck, Siren, SlidersHorizontal, Sparkles, Trash2, Truck, UserRound, X,
} from "lucide-react";

const API = import.meta.env.VITE_API_BASE_URL || "";
type Message = { id: number; sender: string; text: string; created_at: string };
type QuickReply = { label: string; value: string };
type TimelineEntry = { event_type: string; payload: Record<string, unknown>; created_at: string };
type AuditWrite = { idempotency_key: string; action: string; payload: Record<string, unknown>; status: string; attempts: number };
type AuditSummary = {
  awb: string; reason_code: string; language: string; state: string; outcome?: string | null;
  pending_action?: Record<string, unknown> | null; redirect_count: number; reminder_sent: boolean;
  last_customer_message?: string | null; reconciliation_source?: string | null; writes: AuditWrite[];
};
type BrandConfig = { brand: string; tone: string; allowed_actions: string[]; languages: string[] };
type Conversation = {
  id: string; ndr_id: string; awb: string; brand: string; reason_code: string;
  state: string; language: string; outcome?: string | null; pending_action?: Record<string, unknown> | null;
  opted_out: boolean; takeover: boolean; reminder_sent?: boolean; customer_name: string;
  phone_masked: string; city: string; cod_amount?: number | null;
  attempt_no?: number | null; courier_remark?: string | null; payment_link?: string | null;
  created_at: string; updated_at: string; messages_count: number; last_message?: string;
  messages?: Message[]; chat_token?: string; quick_replies?: QuickReply[];
};
type Metrics = {
  total: number; contacted: number; contacted_rate: number; resolved: number; rescued: number;
  rto_confirmed: number; active: number; handed_to_ops: number; human_takeover: number;
  closed_refused: number; opt_outs: number; confirmed_writes: number; rescue_rate: number;
  median_time_to_resolve_minutes: number | null; avg_time_to_resolve_minutes: number | null;
  estimated_cost_inr: number | null; cost_per_rescue_inr: number | null;
};
type AnalyticsBucket = {
  key: string; total: number; contacted: number; replied: number; rescued: number;
  rto_confirmed: number; opt_outs: number; handed_to_ops: number;
  rescue_rate_pct: number; rto_rate_pct: number; avg_messages: number; median_ttr_minutes: number | null;
};
type AnalyticsInsight = { severity: string; title: string; detail: string };
type AnalyticsData = {
  generated_at: string; pii_included: boolean; total_ndrs: number; rescue_rate_pct: number;
  rto_rate_pct: number; opt_out_rate_pct: number; reply_rate_pct: number; median_ttr_minutes: number | null;
  funnel: { stage: string; count: number; pct: number }[];
  roi: {
    rescued: number; rto_confirmed: number; estimated_cost_inr: number; cost_per_rescue_inr: number | null;
    rto_freight_assumption_inr: number; estimated_rto_savings_low_inr: number;
    estimated_rto_savings_inr: number; estimated_rto_savings_high_inr: number;
    net_savings_inr: number; roi_multiple: number;
  };
  sla_aging_open: { under_30m: number; "30m_to_2h": number; "2h_to_6h": number; over_6h: number };
  by_reason: AnalyticsBucket[]; by_language: AnalyticsBucket[]; by_brand: AnalyticsBucket[];
  tms_health: {
    total_writes: number; confirmed_writes: number; confirmation_rate_pct: number;
    retried_recovered: number; lost_response_reconciled: number; existing_timeline_reconciled: number;
    uncertain_pending: number; webhook_receipts: number; pincode_checks: number;
    pincode_unserviceable: number; pincode_unavailable: number; voice_calls_requested: number; brand_policy_blocks: number;
  };
  insights: AnalyticsInsight[];
};

const CANNED_REPLIES: Record<string, { label: string; text: string }[]> = {
  en: [
    { label: "Confirm slot", text: "Hi, this is Dellivery ops. Could you confirm your preferred day and morning/afternoon/evening slot?" },
    { label: "Payment link sent", text: "We’ve verified your prepaid switch request. Your payment link will arrive shortly from the brand/TMS." },
    { label: "Re-attempt confirmed", text: "Good news — your re-attempt delivery is confirmed with our courier partner. Thank you!" },
    { label: "Sorry / recheck", text: "Apologies for the mix-up! We’re reviewing your delivery slot and will confirm the update shortly." },
    { label: "Support info", text: "For billing or refund queries, please contact the brand’s support team directly. I can help reschedule your parcel." },
  ],
  hinglish: [
    { label: "Confirm slot", text: "Hi, Dellivery ops team se. Delivery ke liye kaunsa din aur morning/afternoon/evening slot sahi rahega?" },
    { label: "Payment link sent", text: "Aapka prepaid request confirm ho gaya hai. Payment link brand/TMS se jald aa jayega." },
    { label: "Re-attempt confirmed", text: "Aapki re-delivery courier team ke saath confirm ho gayi hai. Shukriya!" },
    { label: "Sorry / recheck", text: "Galti ke liye sorry! Hum aapka delivery slot abhi check karke confirm kar rahe hain." },
    { label: "Support info", text: "Refund ya billing ke liye brand support team se contact karein. Main delivery reschedule mein help kar sakta hoon." },
  ],
  hi: [
    { label: "Confirm slot", text: "नमस्ते, मैं डिलीवरी ऑपरेशंस टीम से हूँ। कृपया सही दिन और सुबह/दोपहर/शाम का समय बताएं।" },
    { label: "Payment link sent", text: "आपका प्रीपेड अनुरोध कन्फर्म हो गया है। भुगतान लिंक जल्द मिल जाएगा।" },
    { label: "Re-attempt confirmed", text: "आपकी दोबारा डिलीवरी कूरियर टीम के साथ कन्फर्म हो गई है। धन्यवाद!" },
    { label: "Sorry / recheck", text: "असुविधा के लिए खेद है। हम आपका डिलीवरी समय जाँचकर जल्द पुष्टि करेंगे।" },
  ],
  ta: [
    { label: "Confirm slot", text: "வணக்கம், டெலிவரி குழுவிலிருந்து. உங்களுக்கு வசதியான நாள் மற்றும் நேரத்தைத் தெரிவியுங்கள்." },
    { label: "Payment link sent", text: "உங்கள் முன்பணக் கோரிக்கை உறுதிப்படுத்தப்பட்டது. கட்டண இணைப்பு விரைவில் வரும்." },
    { label: "Re-attempt confirmed", text: "மீண்டும் டெலிவரி உறுதிப்படுத்தப்பட்டது. நன்றி!" },
  ],
};

const ALL_ACTIONS = ["reattempt", "address_update", "prepaid", "rto"] as const;
const ALL_LANGUAGES = ["en", "hinglish", "hi", "ta"] as const;

const reasonLabels: Record<string, string> = {
  CUSTOMER_NOT_REACHABLE: "Not reachable",
  ADDRESS_ISSUE: "Address issue",
  FUTURE_DELIVERY_REQUESTED: "Future delivery",
  CUSTOMER_REFUSED: "Customer refused",
  COD_NOT_READY: "COD not ready",
};

const when = (date: string) => new Date(date).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" });
const humanize = (value: string) => value.replaceAll("_", " ").toLowerCase().replace(/^\w/, (c) => c.toUpperCase());
const sharedChatParams = new URLSearchParams(window.location.search);
const sharedTokenParams = new URLSearchParams(window.location.hash.slice(1));
const sharedConversationId = sharedChatParams.get("conversation_id") || "";
const sharedChatToken = sharedTokenParams.get("token") || "";

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (init?.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const path = url.split("?")[0];
  if (path.startsWith("/api/ops") || path === "/api/chat/conversations" || path.startsWith("/api/brands")) {
    const password = sessionStorage.getItem("opsPassword");
    if (password) headers.set("X-Ops-Password", password);
  }
  const response = await fetch(API + url, { ...init, headers });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail || `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

function App() {
  const [route, setRoute] = useState(
    window.location.pathname === "/chat" ? "chat" : window.location.pathname === "/analytics" ? "analytics" : "ops",
  );
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [selected, setSelected] = useState<Conversation | null>(null);
  const [timeline, setTimeline] = useState<TimelineEntry[]>([]);
  const [audit, setAudit] = useState<AuditSummary | null>(null);
  const [analyticsData, setAnalyticsData] = useState<AnalyticsData | null>(null);
  const [nluMisses, setNluMisses] = useState<{
    counts: Record<string, number>;
    review_queue: { id: string; awb: string; reason_code: string; language: string; state: string; redirect_count: number }[];
  } | null>(null);
  const [execBrief, setExecBrief] = useState<{ mode: string; brief: string } | null>(null);
  const [briefLoading, setBriefLoading] = useState(false);
  const [brandOptions, setBrandOptions] = useState<string[]>([]);
  const [remindersRunning, setRemindersRunning] = useState(false);
  const [creatingDemo, setCreatingDemo] = useState(false);
  const [demoReason, setDemoReason] = useState("COD_NOT_READY");
  const [demoLang, setDemoLang] = useState("en");
  const [detailView, setDetailView] = useState<"chat" | "timeline">("chat");
  const [tmsMode, setTmsMode] = useState("checking");
  const [aiInterpretationEnabled, setAiInterpretationEnabled] = useState(false);
  const [metrics, setMetrics] = useState<Metrics | null>(null);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("active");
  const [reasonFilter, setReasonFilter] = useState("");
  const [languageFilter, setLanguageFilter] = useState("");
  const [brandFilter, setBrandFilter] = useState("");
  const [draft, setDraft] = useState("");
  const [error, setError] = useState("");
  const [opsLoaded, setOpsLoaded] = useState(false);
  const [opsAuthRequired, setOpsAuthRequired] = useState(false);
  const [chatAuthRequired, setChatAuthRequired] = useState(false);
  const [loading, setLoading] = useState(false);
  const [polling, setPolling] = useState(false);
  const [voiceCalling, setVoiceCalling] = useState(false);
  const [passwordOpen, setPasswordOpen] = useState(false);
  const [passwordDraft, setPasswordDraft] = useState(sessionStorage.getItem("opsPassword") || "");
  const [brandsOpen, setBrandsOpen] = useState(false);
  const [brands, setBrands] = useState<BrandConfig[]>([]);
  const [brandFormName, setBrandFormName] = useState("");
  const [brandFormTone, setBrandFormTone] = useState("friendly and concise");
  const [brandFormActions, setBrandFormActions] = useState<string[]>([...ALL_ACTIONS]);
  const [brandFormLangs, setBrandFormLangs] = useState<string[]>([...ALL_LANGUAGES]);
  const [helpOpen, setHelpOpen] = useState(false);
  const [sendingText, setSendingText] = useState("");
  const [linkCopied, setLinkCopied] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);

  const loadOps = useCallback(async () => {
    try {
      const params = new URLSearchParams({ status: filter, limit: "100" });
      if (reasonFilter) params.set("reason", reasonFilter);
      if (languageFilter) params.set("language", languageFilter);
      if (brandFilter.trim()) params.set("brand", brandFilter.trim());
      if (query.trim()) params.set("query", query.trim());
      const [rows, totals] = await Promise.all([
        request<Conversation[]>(`/api/ops/conversations?${params.toString()}`),
        request<Metrics>("/api/ops/metrics"),
      ]);
      setConversations(rows);
      setMetrics(totals);
      setOpsLoaded(true);
      setOpsAuthRequired(false);
      setError("");
      if (!selectedId && rows.length) setSelectedId(rows[0].id);
      if (selectedId && rows.every((row) => row.id !== selectedId)) {
        setSelectedId(rows[0]?.id || "");
        if (!rows.length) {
          setSelected(null);
          setTimeline([]);
        }
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : "Could not load operations data";
      const needsAuth = msg.toLowerCase().includes("password");
      setOpsAuthRequired(needsAuth);
      setOpsLoaded(true);
      setError(needsAuth ? "" : msg);
    }
  }, [brandFilter, filter, languageFilter, query, reasonFilter, selectedId]);

  const loadOpsDetail = useCallback(async () => {
    if (!selectedId) return;
    try {
      const [conversation, events, auditData] = await Promise.all([
        request<Conversation>(`/api/ops/conversations/${selectedId}`),
        request<TimelineEntry[]>(`/api/ops/conversations/${selectedId}/timeline`),
        request<AuditSummary>(`/api/ops/conversations/${selectedId}/audit`),
      ]);
      setSelected(conversation);
      setTimeline(events);
      setAudit(auditData);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load conversation");
    }
  }, [selectedId]);

  const loadAnalytics = useCallback(async () => {
    try {
      const [data, brandsRes, missesRes] = await Promise.all([
        request<AnalyticsData>("/api/ops/analytics"),
        request<{ brands: string[] }>("/api/ops/brands-list").catch(() => ({ brands: [] })),
        request<{ counts: Record<string, number>; review_queue: { id: string; awb: string; reason_code: string; language: string; state: string; redirect_count: number }[] }>("/api/ops/nlu-misses").catch(() => null),
      ]);
      setAnalyticsData(data);
      setBrandOptions(brandsRes.brands);
      if (missesRes) setNluMisses(missesRes);
      setOpsAuthRequired(false);
      setError("");
    } catch (e) {
      const msg = e instanceof Error ? e.message : "Could not load analytics";
      const needsAuth = msg.toLowerCase().includes("password");
      setOpsAuthRequired(needsAuth);
      setError(needsAuth ? "" : msg);
    }
  }, []);

  const loadBrandOptions = useCallback(async () => {
    try {
      const res = await request<{ brands: string[] }>("/api/ops/brands-list");
      setBrandOptions(res.brands);
    } catch {
      /* ignore */
    }
  }, []);

  const loadBrands = useCallback(async () => {
    try {
      setBrands(await request<BrandConfig[]>("/api/brands"));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load brand rules");
    }
  }, []);

  const loadChat = useCallback(async () => {
    try {
      if (sharedConversationId && sharedChatToken) {
        const detail = await request<Conversation>(
          `/api/chat/conversations/${sharedConversationId}/messages`,
          { headers: { "X-Chat-Token": sharedChatToken } },
        );
        setConversations([detail]);
        setSelectedId(sharedConversationId);
        setSelected({ ...detail, chat_token: sharedChatToken });
        setChatAuthRequired(false);
        setError("");
        return;
      }
      const rows = await request<Conversation[]>("/api/chat/conversations?limit=80");
      setChatAuthRequired(false);
      setConversations(rows);
      const activeId = rows.some((row) => row.id === selectedId) ? selectedId : rows[0]?.id || "";
      if (activeId !== selectedId) setSelectedId(activeId);
      if (activeId) {
        const active = rows.find((row) => row.id === activeId);
        const detail = await request<Conversation>(`/api/chat/conversations/${activeId}/messages`, {
          headers: active?.chat_token ? { "X-Chat-Token": active.chat_token } : {},
        });
        setSelected({ ...detail, chat_token: active?.chat_token });
      } else {
        setSelected(null);
      }
      setError("");
    } catch (e) {
      const msg = e instanceof Error ? e.message : "Could not load chat";
      const needsAuth = msg.toLowerCase().includes("password");
      setChatAuthRequired(needsAuth);
      setError(needsAuth ? "" : msg);
    }
  }, [selectedId]);

  useEffect(() => {
    const sharedUrl = route === "chat" && sharedConversationId && sharedChatToken
      ? `/chat?${sharedChatParams.toString()}#token=${encodeURIComponent(sharedChatToken)}`
      : route === "chat" ? "/chat" : route === "analytics" ? "/analytics" : "/ops";
    window.history.replaceState({}, "", sharedUrl);
  }, [route]);

  useEffect(() => {
    if (route === "ops") {
      void loadOps();
      if (sessionStorage.getItem("opsPassword")) void loadBrandOptions();
    } else if (route === "analytics") {
      void loadAnalytics();
    } else {
      void loadChat();
    }
    const timer = window.setInterval(() => {
      if (route === "ops" && !opsAuthRequired) {
        void loadOps();
        void loadOpsDetail();
      } else if (route === "analytics" && !opsAuthRequired) {
        void loadAnalytics();
      } else if (route === "chat" && !chatAuthRequired) {
        void loadChat();
      }
    }, 12000);
    return () => window.clearInterval(timer);
  }, [route, loadOps, loadOpsDetail, loadAnalytics, loadBrandOptions, loadChat, opsAuthRequired, chatAuthRequired]);

  useEffect(() => {
    if (route === "ops") void loadOpsDetail();
  }, [route, loadOpsDetail]);

  const chatMessages = useMemo(() => selected?.messages || [], [selected]);
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [selected?.id, selected?.messages?.length, sendingText]);

  useEffect(() => {
    request<{ mode: string; ai_interpretation_enabled: boolean }>("/health")
      .then((health) => {
        setTmsMode(health.mode);
        setAiInterpretationEnabled(health.ai_interpretation_enabled);
      })
      .catch(() => setTmsMode("unavailable"));
  }, []);

  async function sendTextMessage(rawText: string) {
    if (!rawText.trim() || !selectedId || loading) return;
    const text = rawText.trim();
    setDraft("");
    setLoading(true);
    setSendingText(text);
    try {
      if (route === "chat") {
        const token = selected?.chat_token || sharedChatToken;
        if (!token) throw new Error("This conversation has no valid customer chat link.");
        setSelected((current) => current ? {
          ...current,
          quick_replies: [],
          messages: [...(current.messages || []), {
            id: -Date.now(), sender: "customer", text, created_at: new Date().toISOString(),
          }],
        } : current);
        await request<{ reply: string | null; state: string; outcome: string | null }>(
          `/api/chat/conversations/${selectedId}/messages`,
          {
            method: "POST", headers: { "X-Chat-Token": token }, body: JSON.stringify({ text }),
          },
        );
        const detail = await request<Conversation>(`/api/chat/conversations/${selectedId}/messages`, {
          headers: { "X-Chat-Token": token },
        });
        setSelected({ ...detail, chat_token: token });
      } else if (selected?.takeover) {
        setSelected(await request<Conversation>(`/api/ops/conversations/${selectedId}/messages`, {
          method: "POST", body: JSON.stringify({ text }),
        }));
      } else {
        setError("Take over this conversation before sending a message as an operator.");
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Message could not be sent");
      setDraft(text);
      if (route === "chat" && selected?.chat_token) {
        const detail = await request<Conversation>(`/api/chat/conversations/${selectedId}/messages`, {
          headers: { "X-Chat-Token": selected.chat_token },
        }).catch(() => null);
        if (detail) setSelected({ ...detail, chat_token: selected.chat_token });
      }
    } finally {
      setLoading(false);
      setSendingText("");
      if (route === "ops") {
        void loadOps();
        void loadOpsDetail();
      }
    }
  }

  async function sendMessage(event: FormEvent) {
    event.preventDefault();
    await sendTextMessage(draft);
  }

  async function selectConversation(id: string) {
    setSelectedId(id);
    if (route === "ops") {
      setTimeline([]);
      setAudit(null);
    }
    try {
      const detail = await request<Conversation>(
        route === "chat" ? `/api/chat/conversations/${id}/messages` : `/api/ops/conversations/${id}`,
        route === "chat" ? {
          headers: {
            "X-Chat-Token": conversations.find((row) => row.id === id)?.chat_token
              || (id === sharedConversationId ? sharedChatToken : ""),
          },
        } : undefined,
      );
      setSelected(route === "chat" ? {
        ...detail,
        chat_token: conversations.find((row) => row.id === id)?.chat_token || sharedChatToken,
      } : detail);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load conversation");
    }
  }

  async function changeTakeover() {
    if (!selected) return;
    const action = selected.takeover ? "release" : "takeover";
    try {
      const updated = await request<Conversation>(`/api/ops/conversations/${selected.id}/${action}`, { method: "POST" });
      setSelected(updated);
      void loadOps();
      void loadOpsDetail();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not update takeover status");
    }
  }

  async function retryPendingWrite() {
    if (!selected) return;
    try {
      const updated = await request<Conversation>(`/api/ops/conversations/${selected.id}/retry-write`, { method: "POST" });
      setSelected(updated);
      void loadOps();
      void loadOpsDetail();
    } catch (e) {
      setError(e instanceof Error ? e.message : "TMS write retry failed");
    }
  }

  async function manualResolve(outcome: "reattempt" | "prepaid" | "rto" | "address_update") {
    if (!selected) return;
    try {
      const updated = await request<Conversation>(`/api/ops/conversations/${selected.id}/resolve`, {
        method: "POST",
        body: JSON.stringify({ outcome }),
      });
      setSelected(updated);
      setError(`Marked ${selected.awb} resolved (${humanize(outcome)}).`);
      void loadOps();
      void loadOpsDetail();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not resolve conversation");
    }
  }

  async function requestVoiceCall() {
    if (!selected) return;
    setVoiceCalling(true);
    try {
      const result = await request<{ queued: boolean; mode: string; awb: string }>(
        `/api/ops/conversations/${selected.id}/voice-call`, { method: "POST" },
      );
      setError(`Voice call ${result.mode === "dispatched" ? "dispatched" : "queued (simulated)"} for ${result.awb}.`);
      void loadOpsDetail();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Voice call escalation failed");
    } finally {
      setVoiceCalling(false);
    }
  }

  async function copyChatLink() {
    if (!selected) return;
    try {
      const { url } = await request<{ url: string }>(
        `/api/ops/conversations/${selected.id}/chat-link`, { method: "POST" },
      );
      await navigator.clipboard.writeText(url);
      setLinkCopied(true);
      window.setTimeout(() => setLinkCopied(false), 2500);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not create customer chat link");
    }
  }

  async function createDemoChat() {
    setCreatingDemo(true);
    try {
      const created = await request<Conversation>("/api/ops/demo-chat", {
        method: "POST",
        body: JSON.stringify({ reason_code: demoReason, language: demoLang }),
      });
      setConversations((prev) => [created, ...prev.filter((row) => row.id !== created.id)]);
      setSelectedId(created.id);
      setSelected(created);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not create demo chat");
    } finally {
      setCreatingDemo(false);
    }
  }

  async function pollNow() {
    setPolling(true);
    try {
      const result = await request<{ ingested: number }>("/api/ops/poll", { method: "POST" });
      setError(result.ingested ? `Synced ${result.ingested} new NDRs.` : "TMS is up to date.");
      void loadOps();
    } catch (e) {
      setError(e instanceof Error ? e.message : "TMS sync failed");
    } finally {
      setPolling(false);
    }
  }

  async function runRemindersNow() {
    setRemindersRunning(true);
    try {
      const res = await request<{ reminders_sent: number; handed_to_ops: number }>("/api/ops/reminders/run", { method: "POST" });
      setError(`Reminders sent: ${res.reminders_sent} · Escalated to ops: ${res.handed_to_ops}.`);
      void loadOps();
      void loadOpsDetail();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not run reminders");
    } finally {
      setRemindersRunning(false);
    }
  }

  async function exportCsv() {
    try {
      const params = new URLSearchParams({ status: filter });
      if (reasonFilter) params.set("reason", reasonFilter);
      if (languageFilter) params.set("language", languageFilter);
      if (brandFilter.trim()) params.set("brand", brandFilter.trim());
      const headers = new Headers();
      const password = sessionStorage.getItem("opsPassword");
      if (password) headers.set("X-Ops-Password", password);
      const res = await fetch(`${API}/api/ops/export.csv?${params.toString()}`, { headers });
      if (!res.ok) throw new Error(`Export failed (${res.status})`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "dellivery-ndr-export.csv";
      link.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setError(e instanceof Error ? e.message : "CSV export failed");
    }
  }

  async function generateBrief() {
    setBriefLoading(true);
    try {
      const res = await request<{ mode: string; pii_sent: boolean; brief: string }>("/api/ops/analytics/ai-brief", { method: "POST" });
      setExecBrief({ mode: res.mode, brief: res.brief });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not generate brief");
    } finally {
      setBriefLoading(false);
    }
  }

  async function saveBrandConfig(event: FormEvent) {
    event.preventDefault();
    const name = brandFormName.trim();
    if (!name) return;
    try {
      await request<BrandConfig>(`/api/brands/${encodeURIComponent(name)}`, {
        method: "PUT",
        body: JSON.stringify({
          tone: brandFormTone,
          allowed_actions: brandFormActions,
          languages: brandFormLangs,
        }),
      });
      setBrandFormName("");
      await loadBrands();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save brand rule");
    }
  }

  async function deleteBrandConfig(name: string) {
    try {
      await request(`/api/brands/${encodeURIComponent(name)}`, { method: "DELETE" });
      await loadBrands();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not delete brand rule");
    }
  }

  function toggleListValue(list: string[], value: string, setter: (next: string[]) => void) {
    setter(list.includes(value) ? list.filter((item) => item !== value) : [...list, value]);
  }

  function savePassword(event: FormEvent) {
    event.preventDefault();
    sessionStorage.setItem("opsPassword", passwordDraft);
    setPasswordOpen(false);
    if (route === "ops") void loadOps();
    else if (route === "analytics") void loadAnalytics();
    else void loadChat();
  }

  function openBrandsModal() {
    setBrandsOpen(true);
    void loadBrands();
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <button className="brand-lockup" onClick={() => setRoute("ops")} aria-label="Go to operations">
          <span className="brand-icon"><PackageCheck size={19} /></span>
          <span><strong>Dellivery</strong><small>RESCUE DESK</small></span>
        </button>
        <div className="topbar-center"><span className="live-dot" /> PILOT WORKSPACE <span className="topbar-divider">/</span> INDIA</div>
        <div className="topbar-actions">
          <button className="icon-btn" title="Ops password" aria-label="Ops password" onClick={() => setPasswordOpen(true)}><ShieldCheck size={17} /></button>
          <button className="profile-chip" onClick={() => setPasswordOpen(true)}><span className="avatar avatar-sm">{opsAuthRequired || chatAuthRequired ? "?" : "RG"}</span><span>{opsAuthRequired || chatAuthRequired ? "Sign in" : "Ops team"}</span><ChevronDown size={14} /></button>
        </div>
      </header>

      <div className="workspace">
        <aside className="sidebar">
          <div className="sidebar-label">WORKSPACE</div>
          <button className={`nav-item ${route === "ops" ? "active" : ""}`} onClick={() => setRoute("ops")} aria-label="Operations" title="Operations"><Activity size={17} /> Operations {!opsAuthRequired && metrics ? <span className="nav-count">{metrics.active}</span> : null}</button>
          <button className={`nav-item ${route === "analytics" ? "active" : ""}`} onClick={() => setRoute("analytics")} aria-label="Analytics" title="Analytics"><BarChart3 size={17} /> Analytics</button>
          <button className={`nav-item ${route === "chat" ? "active" : ""}`} onClick={() => setRoute("chat")} aria-label="Customer chat" title="Customer chat"><MessageCircle size={17} /> Customer chat</button>
          <button className="nav-item" onClick={openBrandsModal} aria-label="Brand rules" title="Brand rules"><SlidersHorizontal size={17} /> Brand rules</button>
          <div className="sidebar-label sidebar-section">MONITORING</div>
          <div className="status-card"><span className="status-icon"><Truck size={15} /></span><span><b>TMS connection</b><small><i className={`live-dot ${tmsMode === "unavailable" ? "offline" : ""}`} /> {humanize(tmsMode)} mode</small></span><ArrowUpRight size={14} /></div>
          <div className="sidebar-bottom">
            <div className="safety-note"><ShieldCheck size={15} /><span>Customer numbers are masked.<br />{aiInterpretationEnabled ? "Some chat text may be sent externally after partial masking." : "No chat data is sent to an AI service."}</span></div>
            <span className="version">NDR RESCUE · PILOT 1.0</span>
          </div>
        </aside>

        <main className="main-content">
          {route === "ops" ? (
            <section className="ops-page">
              <div className="page-heading">
                <div><div className="eyebrow">OVERVIEW <span>/</span> NDR MANAGEMENT</div><h1>Operations desk</h1><p>Monitor failed deliveries, rescue shipments, and step in when needed.</p></div>
                <div className="header-actions">
                  <button className="button button-outline" onClick={() => void runRemindersNow()} disabled={remindersRunning || opsAuthRequired}><BellRing size={14} />{remindersRunning ? "Checking…" : "Run reminders"}</button>
                  <button className="button button-outline" onClick={() => void exportCsv()} disabled={opsAuthRequired}><Download size={14} />Export CSV</button>
                  <button className="button button-outline" onClick={() => void pollNow()} disabled={polling || opsAuthRequired}><ArrowDown size={15} />{polling ? "Syncing…" : "Sync TMS"}</button>
                </div>
              </div>
              <div className="metric-grid">
                <Metric icon={<Activity size={17} />} label="Contacted" value={metrics?.contacted ?? "—"} hint={`${metrics?.contacted_rate ?? 0}% of ${metrics?.total ?? 0} NDRs · ${metrics?.active ?? 0} open`} tone="blue" />
                <Metric icon={<PackageCheck size={17} />} label="Shipments rescued" value={metrics?.rescued ?? "—"} hint={`${metrics?.rescue_rate ?? 0}% rescue · ${metrics?.rto_confirmed ?? 0} RTO`} tone="green" />
                <Metric icon={<Clock3 size={17} />} label="Median resolve" value={metrics?.median_time_to_resolve_minutes == null ? "—" : `${metrics.median_time_to_resolve_minutes}m`} hint={`${metrics?.confirmed_writes ?? 0} confirmed writes · ${metrics?.handed_to_ops ?? 0} escalated`} tone="amber" />
                <Metric icon={<ShieldCheck size={17} />} label="Est. cost / rescue" value={metrics?.cost_per_rescue_inr == null ? "—" : `₹${metrics.cost_per_rescue_inr.toFixed(2)}`} hint={`Estimated · ${metrics?.opt_outs ?? 0} opt-outs`} tone="violet" />
              </div>
              <div className="workboard">
                <div className="queue-panel">
                  <div className="queue-heading"><div><h2>Conversations <span className="count-pill">{conversations.length}</span></h2><p>Review and assist customer cases</p></div></div>
                  <div className="queue-tools queue-tools-extended">
                    <label className="searchbox"><Search size={15} /><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search AWB or NDR" /></label>
                    <label className="searchbox"><input list="brand-options" value={brandFilter} onChange={(e) => setBrandFilter(e.target.value)} placeholder="Filter brand" /></label>
                    <datalist id="brand-options">{brandOptions.map((brand) => <option key={brand} value={brand} />)}</datalist>
                    <select value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Conversation status">
                      <option value="all">All statuses</option>
                      <option value="active">All active</option>
                      <option value="handed_to_ops">Handed to ops</option>
                      <option value="human">Human takeover</option>
                      <option value="resolved">Resolved</option>
                      <option value="closed_refused">Closed (refused)</option>
                      <option value="opted_out">Opted out</option>
                    </select>
                    <select value={reasonFilter} onChange={(e) => setReasonFilter(e.target.value)} aria-label="NDR reason">
                      <option value="">All reasons</option>{Object.entries(reasonLabels).map(([code, label]) => <option value={code} key={code}>{label}</option>)}
                    </select>
                    <select value={languageFilter} onChange={(e) => setLanguageFilter(e.target.value)} aria-label="Language">
                      <option value="">All languages</option>
                      <option value="en">English</option>
                      <option value="hinglish">Hinglish</option>
                      <option value="hi">Hindi</option>
                      <option value="ta">Tamil</option>
                    </select>
                  </div>
                  <div className="conversation-list">
                    {opsAuthRequired && <div className="empty-list"><ShieldCheck size={18} /><span>Sign in with the ops password to load conversations.</span><button className="button button-dark" onClick={() => setPasswordOpen(true)}>Enter Ops password</button></div>}
                    {!opsAuthRequired && !opsLoaded && <div className="empty-list"><Clock3 size={18} /><span>Loading conversations…</span></div>}
                    {conversations.map((item) => <ConversationRow key={item.id} item={item} active={selectedId === item.id} onClick={() => void selectConversation(item.id)} />)}
                    {!opsAuthRequired && opsLoaded && !conversations.length && <div className="empty-list"><Search size={20} /><span>No conversations match these filters.</span></div>}
                  </div>
                  <div className="queue-footer">Showing latest {conversations.length} conversations <button onClick={() => void loadOps()}>Refresh</button></div>
                </div>
                <div className="detail-panel">
                  {selected ? (
                    <>
                      <div className="detail-header">
                        <div className="customer-heading"><span className="avatar">{initials(selected.customer_name)}</span><div><h2>{selected.customer_name}</h2><p>{selected.phone_masked} <span>·</span> {selected.city}</p></div></div>
                        <div className="header-actions"><StatePill state={selected.state} /><button className="icon-btn" title="View timeline" onClick={() => setDetailView(detailView === "chat" ? "timeline" : "chat")}><Clock3 size={17} /></button></div>
                      </div>
                      <div className="shipment-strip">
                        <div><span className="strip-label">SHIPMENT</span><strong>{selected.awb}</strong></div>
                        <div><span className="strip-label">BRAND</span><strong>{selected.brand}{selected.cod_amount ? ` · ₹${selected.cod_amount}` : ""}</strong></div>
                        <div><span className="strip-label">NDR REASON</span><strong>{reasonLabels[selected.reason_code] || humanize(selected.reason_code)}</strong></div>
                        <div><span className="strip-label">LANGUAGE</span><strong>{selected.language.toUpperCase()}</strong></div>
                      </div>
                      {selected.payment_link && <div className="payment-strip">Payment link: <a href={selected.payment_link} target="_blank" rel="noreferrer">{selected.payment_link}</a></div>}
                      <div className="detail-tabs">
                        <button className={detailView === "chat" ? "selected" : ""} onClick={() => setDetailView("chat")}><MessageCircle size={13} /> Conversation</button>
                        <button className={detailView === "timeline" ? "selected" : ""} onClick={() => setDetailView("timeline")}><Clock3 size={13} /> Shipment timeline ({timeline.length})</button>
                      </div>
                      {detailView === "chat" ? <div className="chat-log">
                        {selected.messages?.map((message) => <ChatBubble key={message.id} message={message} />)}
                        {!selected.messages?.length && <div className="empty-list"><MessageCircle size={20} />No messages yet.</div>}
                        <div ref={endRef} />
                      </div> : <div className="timeline-log">
                        {audit && <div className="audit-card">
                          <div className="audit-head"><strong>Audit summary</strong><span>{audit.reconciliation_source ? `Reconciled: ${humanize(audit.reconciliation_source)}` : audit.outcome ? `Outcome: ${humanize(audit.outcome)}` : `State: ${humanize(audit.state)}`}</span></div>
                          <div className="audit-grid">
                            <div><small>Last customer reply</small><b>{audit.last_customer_message || "No reply yet"}</b></div>
                            <div><small>Flags</small><b>{audit.reminder_sent ? "Reminder sent" : "No reminder"} · {audit.redirect_count} redirect(s)</b></div>
                          </div>
                          {audit.writes.map((w) => <div className="audit-write" key={w.idempotency_key}>
                            <code>{w.action}</code><span>{w.status} ({w.attempts} try)</span><small>{w.idempotency_key}</small>
                          </div>)}
                        </div>}
                        {timeline.map((event, index) => {
                          const detailObj = event.payload || {};
                          const summaryText = Object.keys(detailObj).length ? JSON.stringify(detailObj) : "";
                          return <div className="timeline-item" key={`${event.event_type}-${event.created_at}-${index}`}>
                          <span className="timeline-marker"><span /></span><div><strong>{humanize(event.event_type)}</strong><time>{new Date(event.created_at).toLocaleString("en-IN")}</time>
                          {summaryText && <small>{summaryText}</small>}
                          </div>
                        </div>;
                        })}
                        {!timeline.length && <div className="empty-list"><Clock3 size={20} />No TMS events recorded.</div>}
                      </div>}
                      <div className="operator-bar">
                        <div className="operator-status"><span className={selected.takeover ? "status-dot orange" : "status-dot"} />{selected.takeover ? "You have taken over" : "Agent is handling this conversation"}</div>
                        <div className="operator-actions">
                          <button className={`button ${selected.takeover ? "button-outline" : "button-dark"}`} onClick={() => void changeTakeover()}><Headset size={15} />{selected.takeover ? "Release to agent" : "Take over"}</button>
                          <button className="button button-outline" onClick={() => void copyChatLink()}><MessageCircle size={14} />{linkCopied ? "Link copied" : "Copy chat link"}</button>
                          {!selected.opted_out && !["resolved", "closed_refused"].includes(selected.state) && (
                            <button className="button button-outline" onClick={() => void requestVoiceCall()} disabled={voiceCalling}><PhoneCall size={14} />{voiceCalling ? "Calling…" : "Voice call"}</button>
                          )}
                          {["handed_to_ops", "human"].includes(selected.state) && selected.pending_action && <button className="button button-warning" onClick={() => void retryPendingWrite()}><Activity size={14} />Retry TMS write</button>}
                        </div>
                      </div>
                      {["handed_to_ops", "human"].includes(selected.state) && !selected.opted_out && (
                        <div className="resolve-bar">
                          <span>Manual resolve:</span>
                          <button type="button" onClick={() => void manualResolve("reattempt")}>Rescued (Re-attempt)</button>
                          <button type="button" onClick={() => void manualResolve("prepaid")}>Mark Prepaid</button>
                          <button type="button" onClick={() => void manualResolve("address_update")}>Address Fixed</button>
                          <button type="button" className="rto-btn" onClick={() => void manualResolve("rto")}>Confirm RTO</button>
                        </div>
                      )}
                      {["resolved", "closed_refused", "opted_out", "human", "handed_to_ops"].includes(selected.state) &&
                        <div className="chat-status-banner">{selected.state === "resolved" ? `This delivery conversation is complete${selected.outcome ? ` (${humanize(selected.outcome)})` : ""}.` : selected.state === "opted_out" ? "This customer has opted out of further messages." : selected.state === "closed_refused" ? "This conversation is closed." : "An operations team member is handling this conversation."}</div>}
                      {selected.takeover && !selected.opted_out && !["resolved", "closed_refused", "handed_to_ops"].includes(selected.state) && (
                        <div className="canned-bar">
                          {(CANNED_REPLIES[selected.language] || CANNED_REPLIES.en).map((item) => (
                            <button type="button" key={item.label} onClick={() => setDraft(item.text)}>{item.label}</button>
                          ))}
                        </div>
                      )}
                      <form className="message-compose" onSubmit={(e) => void sendMessage(e)}>
                        <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder={selected.takeover ? "Reply as an operator…" : "Take over to send a message"} disabled={!selected.takeover || loading || selected.opted_out || ["resolved", "closed_refused", "handed_to_ops"].includes(selected.state)} />
                        <button className="send-btn" type="submit" disabled={!selected.takeover || !draft.trim() || loading || selected.opted_out || ["resolved", "closed_refused", "handed_to_ops"].includes(selected.state)}><Send size={16} /></button>
                      </form>
                    </>
                  ) : <div className="empty-detail"><div className="empty-icon"><MessageCircle size={22} /></div><h3>Select a conversation</h3><p>Choose an NDR from the queue to view its timeline and chat.</p></div>}
                </div>
              </div>
              <div className="page-footer"><span><ShieldCheck size={14} /> Safe operations are on: explicit confirmation required before every TMS write.</span><button onClick={() => setHelpOpen(true)}><CircleHelp size={14} /> Need help?</button></div>
            </section>
          ) : route === "analytics" ? (
            <section className="ops-page analytics-page">
              <div className="page-heading">
                <div><div className="eyebrow">ANALYTICS <span>/</span> ZERO-PII INSIGHTS</div><h1>Performance &amp; ROI</h1><p>Aggregated rescue funnel, RTO freight savings, SLA aging, and TMS reliability. No chat PII leaves your server.</p></div>
                <div className="header-actions">
                  <button className="button button-outline" onClick={() => void exportCsv()} disabled={opsAuthRequired}><Download size={14} />Export CSV</button>
                  <button className="button button-dark" onClick={() => void generateBrief()} disabled={briefLoading || opsAuthRequired}><Sparkles size={14} />{briefLoading ? "Generating…" : "Generate executive brief"}</button>
                </div>
              </div>
              {opsAuthRequired && <div className="empty-list card-panel"><ShieldCheck size={20} /><span>Enter the ops password to view analytics.</span><button className="button button-dark" onClick={() => setPasswordOpen(true)}>Enter Ops password</button></div>}
              {analyticsData && <>
                <div className="metric-grid">
                  <Metric icon={<PackageCheck size={17} />} label="Avoided RTO freight" value={`₹${analyticsData.roi.estimated_rto_savings_inr.toLocaleString("en-IN")}`} hint={`Range ₹${analyticsData.roi.estimated_rto_savings_low_inr.toLocaleString("en-IN")}–₹${analyticsData.roi.estimated_rto_savings_high_inr.toLocaleString("en-IN")}`} tone="green" />
                  <Metric icon={<Activity size={17} />} label="Net savings" value={`₹${analyticsData.roi.net_savings_inr.toLocaleString("en-IN")}`} hint={`${analyticsData.roi.roi_multiple}× ROI vs ₹${analyticsData.roi.estimated_cost_inr.toFixed(2)} est. cost`} tone="blue" />
                  <Metric icon={<Clock3 size={17} />} label="Reply / rescue rate" value={`${analyticsData.rescue_rate_pct}%`} hint={`${analyticsData.reply_rate_pct}% replied · ${analyticsData.rto_rate_pct}% RTO`} tone="amber" />
                  <Metric icon={<ShieldCheck size={17} />} label="TMS write health" value={`${analyticsData.tms_health.confirmation_rate_pct}%`} hint={`${analyticsData.tms_health.lost_response_reconciled} reconciled · ${analyticsData.tms_health.uncertain_pending} pending`} tone="violet" />
                </div>

                {execBrief && <div className="card-panel brief-card">
                  <div className="card-head"><h3><Sparkles size={14} /> Executive brief</h3><span className="state-pill resolved">{execBrief.mode === "llm" ? "AI brief (0 PII)" : "Rule-based brief (0 PII)"}</span></div>
                  <pre>{execBrief.brief}</pre>
                </div>}

                <div className="analytics-grid-2">
                  <div className="card-panel">
                    <div className="card-head"><h3>Rescue funnel</h3><small>{analyticsData.total_ndrs} total NDRs</small></div>
                    <div className="funnel-list">
                      {analyticsData.funnel.map((step) => <div className="funnel-row" key={step.stage}>
                        <span>{step.stage}</span>
                        <div className="bar-track"><div className="bar-fill" style={{ width: `${Math.max(step.pct, step.count > 0 ? 3 : 0)}%` }} /></div>
                        <strong>{step.count}</strong>
                        <small>{step.pct}%</small>
                      </div>)}
                    </div>
                  </div>

                  <div className="card-panel">
                    <div className="card-head"><h3>TMS integration &amp; safety</h3><small>Live operational counters</small></div>
                    <div className="health-grid">
                      <div><small>Confirmed writes</small><strong>{analyticsData.tms_health.confirmed_writes} / {analyticsData.tms_health.total_writes}</strong></div>
                      <div><small>Lost-response reconciled</small><strong>{analyticsData.tms_health.lost_response_reconciled}</strong></div>
                      <div><small>Retries recovered</small><strong>{analyticsData.tms_health.retried_recovered}</strong></div>
                      <div><small>Uncertain pending</small><strong>{analyticsData.tms_health.uncertain_pending}</strong></div>
                      <div><small>Pincode checks (bad/err)</small><strong>{analyticsData.tms_health.pincode_checks} ({analyticsData.tms_health.pincode_unserviceable}/{analyticsData.tms_health.pincode_unavailable})</strong></div>
                      <div><small>Webhooks / Voice / Blocks</small><strong>{analyticsData.tms_health.webhook_receipts} / {analyticsData.tms_health.voice_calls_requested} / {analyticsData.tms_health.brand_policy_blocks}</strong></div>
                    </div>
                    <div className="sla-strip">
                      <span>Open SLA aging:</span>
                      <b className="sla-ok">&lt;30m: {analyticsData.sla_aging_open.under_30m}</b>
                      <b className="sla-mid">30m–2h: {analyticsData.sla_aging_open["30m_to_2h"]}</b>
                      <b className="sla-warn">2–6h: {analyticsData.sla_aging_open["2h_to_6h"]}</b>
                      <b className="sla-bad">&gt;6h: {analyticsData.sla_aging_open.over_6h}</b>
                    </div>
                  </div>
                </div>

                <div className="card-panel">
                  <div className="card-head"><h3>Actionable insights</h3><small>Generated strictly from aggregate metrics</small></div>
                  <div className="insight-list">
                    {analyticsData.insights.map((ins, idx) => <div className={`insight-item ${ins.severity}`} key={`${ins.title}-${idx}`}>
                      <strong>{ins.title}</strong><p>{ins.detail}</p>
                    </div>)}
                  </div>
                </div>

                <div className="analytics-grid-2">
                  <BreakdownTable title="By failure reason" rows={analyticsData.by_reason} labelFn={(k) => reasonLabels[k] || humanize(k)} />
                  <BreakdownTable title="By language" rows={analyticsData.by_language} labelFn={(k) => k.toUpperCase()} />
                </div>

                <BreakdownTable title="Top brands (by NDR volume)" rows={analyticsData.by_brand} labelFn={(k) => k} />

                {nluMisses && <div className="card-panel">
                  <div className="card-head"><h3>NLU confidence &amp; weekly learning loop</h3><small>Zero PII · Local semantic matcher + feedback queue</small></div>
                  <div className="sla-strip" style={{ marginTop: 0 }}>
                    <b className="sla-ok">Semantic matches: {nluMisses.counts.semantic_matches ?? 0}</b>
                    <b className="sla-mid">Disambiguations: {nluMisses.counts.disambiguations ?? 0}</b>
                    <b className="sla-warn">Off-topic handoffs: {nluMisses.counts.off_topic_handoffs ?? 0}</b>
                    <b className="sla-warn">Human takeovers: {nluMisses.counts.human_takeovers ?? 0}</b>
                    <b className="sla-bad">Brand blocks: {nluMisses.counts.brand_blocks ?? 0}</b>
                  </div>
                </div>}
              </>}
            </section>
          ) : (
            <section className="chat-page">
              <div className="page-heading">
                <div><div className="eyebrow">PILOT PREVIEW <span>/</span> CUSTOMER CHAT</div><h1>Chat simulator</h1><p>Try the customer flow using a pilot NDR or start a fresh test chat.</p></div>
                <div className="header-actions">
                  <select value={demoReason} onChange={(e) => setDemoReason(e.target.value)} aria-label="Demo NDR reason" className="demo-select">
                    {Object.entries(reasonLabels).map(([code, label]) => <option value={code} key={code}>{label}</option>)}
                  </select>
                  <select value={demoLang} onChange={(e) => setDemoLang(e.target.value)} aria-label="Demo language" className="demo-select">
                    <option value="en">EN</option><option value="hinglish">Hinglish</option><option value="hi">HI</option><option value="ta">TA</option>
                  </select>
                  <button className="button button-dark" onClick={() => void createDemoChat()} disabled={creatingDemo || chatAuthRequired}>
                    {creatingDemo ? "Starting…" : "+ New test chat"}
                  </button>
                  <button className="button button-outline" onClick={() => setRoute("ops")}><ArrowLeft size={15} /> Back to operations</button>
                </div>
              </div>
              <div className="chat-simulator">
                <div className={`simulator-rail ${chatAuthRequired || !selected ? "mobile-visible" : ""}`}>
                  <div className="simulator-title"><h2>Choose an NDR</h2><span className="count-pill">{conversations.length}</span></div>
                  {chatAuthRequired && <div className="empty-list"><ShieldCheck size={18} /><span>Sign in with the ops password to list pilot chats.</span><button className="button button-dark" onClick={() => setPasswordOpen(true)}>Enter Ops password</button></div>}
                  {conversations.slice(0, 100).map((item) => <ConversationRow key={item.id} item={item} active={selectedId === item.id} onClick={() => void selectConversation(item.id)} />)}
                </div>
                <div className="simulator-body">
                  {selected ? <>
                    <div className="sim-top"><div className="customer-heading"><span className="avatar">{initials(selected.customer_name)}</span><div><h2>{selected.customer_name}</h2><p>{selected.awb} · {humanize(selected.state)}</p></div></div><span className="secure-tag"><ShieldCheck size={14} /> Demo</span></div>
                    <div className="whatsapp-wall">
                      <div className="date-divider"><span>Today</span></div>
                      {chatMessages.map((message) => <ChatBubble key={message.id} message={message} />)}
                      {sendingText && <div className="typing-indicator">Dellivery is replying…</div>}
                      {["resolved", "closed_refused", "opted_out", "human", "handed_to_ops"].includes(selected.state) &&
                        <div className="chat-status-banner">{selected.state === "resolved" ? "Your delivery request is complete." : selected.state === "opted_out" ? "You have opted out of further messages." : selected.state === "closed_refused" ? "This conversation is closed." : "An operations team member will help you here."}</div>}
                      <div ref={endRef} />
                    </div>
                    {selected.quick_replies && selected.quick_replies.length > 0 && !selected.opted_out && !loading && (
                      <div className="quick-reply-bar">
                        {selected.quick_replies.map((btn) => (
                          <button type="button" key={btn.label} onClick={() => void sendTextMessage(btn.value)}>
                            {btn.label}
                          </button>
                        ))}
                      </div>
                    )}
                    <form className="sim-compose" onSubmit={(e) => void sendMessage(e)}>
                      <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder={
                        selected.opted_out ? "This customer has opted out"
                          : selected.state === "resolved" ? "Conversation resolved — choose an active NDR"
                            : selected.state === "closed_refused" ? "Conversation closed — choose an active NDR"
                              : ["human", "handed_to_ops"].includes(selected.state) ? "Handed to ops — choose an active NDR"
                                : "Type a customer reply…"
                      } disabled={selected.opted_out || loading || ["resolved", "closed_refused", "human", "handed_to_ops"].includes(selected.state)} />
                      <button className="send-btn" type="submit" disabled={selected.opted_out || !draft.trim() || loading || ["resolved", "closed_refused", "human", "handed_to_ops"].includes(selected.state)}><Send size={16} /></button>
                    </form>
                    <div className="sim-note"><ShieldCheck size={13} />{aiInterpretationEnabled
                      ? "AI interpretation is enabled; some chat text may be sent externally after partial masking."
                      : "No chat data is sent to an AI service."} Confirmed responses are written to the TMS.</div>
                  </> : <div className="empty-detail"><div className="empty-icon"><MessageCircle size={22} /></div><h3>Pick a sample conversation</h3><p>Reply in natural language to test dates, address corrections, opt-out, and more.</p></div>}
                </div>
              </div>
            </section>
          )}
        </main>
      </div>

      {error && <div className="toast"><Siren size={15} />{error}<button onClick={() => setError("")} aria-label="Dismiss"><X size={15} /></button></div>}
      {passwordOpen && <div className="modal-backdrop" onClick={() => setPasswordOpen(false)}><form className="password-modal" onSubmit={savePassword} onClick={(e) => e.stopPropagation()}><button type="button" className="modal-close" onClick={() => setPasswordOpen(false)}><X size={17} /></button><div className="modal-icon"><ShieldCheck size={20} /></div><h2>Ops console access</h2><p>Enter the configured operations password. Stored only in this browser session.</p><input type="password" value={passwordDraft} onChange={(e) => setPasswordDraft(e.target.value)} placeholder="OPS_PASSWORD" autoFocus /><button className="button button-dark" type="submit"><Check size={15} /> Save password</button></form></div>}
      {brandsOpen && <div className="modal-backdrop" onClick={() => setBrandsOpen(false)}><div className="password-modal wide-modal" onClick={(e) => e.stopPropagation()}>
        <button type="button" className="modal-close" onClick={() => setBrandsOpen(false)}><X size={17} /></button>
        <div className="modal-icon"><SlidersHorizontal size={20} /></div>
        <h2>Brand rules</h2>
        <p>Allowed actions are enforced immediately at runtime (opt-out is always allowed). Tone and languages are saved for Phase 2 copy customization.</p>
        <form className="brand-form" onSubmit={(e) => void saveBrandConfig(e)}>
          <div className="brand-field">
            <label htmlFor="brand-name-input">Brand name</label>
            <input id="brand-name-input" list="brand-options" value={brandFormName} onChange={(e) => setBrandFormName(e.target.value)} placeholder="Select or type a brand (e.g. Wakefit)" required />
          </div>
          <div className="brand-field">
            <label htmlFor="brand-tone-input">Tone</label>
            <input id="brand-tone-input" value={brandFormTone} onChange={(e) => setBrandFormTone(e.target.value)} placeholder="e.g. warm and concise" />
          </div>
          <div className="checkbox-row">
            <span>Actions</span>
            <div className="checkbox-options">
              {ALL_ACTIONS.map((action) => (
                <label key={action}>
                  <input type="checkbox" checked={brandFormActions.includes(action)} onChange={() => toggleListValue(brandFormActions, action, setBrandFormActions)} />
                  {action === "rto" ? "RTO" : humanize(action)}
                </label>
              ))}
            </div>
          </div>
          <div className="checkbox-row">
            <span>Languages</span>
            <div className="checkbox-options">
              {ALL_LANGUAGES.map((lang) => (
                <label key={lang}>
                  <input type="checkbox" checked={brandFormLangs.includes(lang)} onChange={() => toggleListValue(brandFormLangs, lang, setBrandFormLangs)} />
                  {lang === "en" ? "English" : lang === "hi" ? "Hindi" : lang === "ta" ? "Tamil" : "Hinglish"}
                </label>
              ))}
            </div>
          </div>
          <button className="button button-dark" type="submit"><Check size={14} /> Save brand rule</button>
        </form>
        <div className="brand-list">
          {brands.map((b) => <div className="brand-row" key={b.brand}>
            <div><strong>{b.brand}</strong><small>{b.tone} · Actions: {b.allowed_actions.join(", ")} · Languages: {b.languages.join(", ")}</small></div>
            <button type="button" className="icon-btn" title="Delete brand rule" onClick={() => void deleteBrandConfig(b.brand)}><Trash2 size={14} /></button>
          </div>)}
          {!brands.length && <div className="empty-list"><span>No custom brand rules yet. Default allows all actions and languages.</span></div>}
        </div>
      </div></div>}
      {helpOpen && <div className="modal-backdrop" onClick={() => setHelpOpen(false)}><div className="password-modal wide-modal" onClick={(e) => e.stopPropagation()}>
        <button type="button" className="modal-close" onClick={() => setHelpOpen(false)}><X size={17} /></button>
        <div className="modal-icon"><CircleHelp size={20} /></div>
        <h2>Operations guide</h2>
        <ul className="help-list">
          <li><strong>Safety gate:</strong> Every TMS write requires explicit customer confirmation and uses an idempotency key.</li>
          <li><strong>Uncertain writes:</strong> If a TMS write times out, the app reconciles against the shipment state before escalating to <em>Handed to ops</em>.</li>
          <li><strong>Wrong reschedule:</strong> Open the Shipment timeline tab to verify customer confirmation, idempotency key, and TMS write status; use <em>Take over</em> to message the customer directly.</li>
          <li><strong>Voice escalation:</strong> For non-reply cases, trigger a voice call (simulated locally or dispatched via <code>VOICE_CALL_WEBHOOK_URL</code>).</li>
        </ul>
      </div></div>}
    </div>
  );
}

function Metric({ icon, label, value, hint, tone }: { icon: ReactNode; label: string; value: string | number; hint: string; tone: string }) {
  return <article className="metric-card"><div className={`metric-icon ${tone}`}>{icon}</div><div className="metric-label">{label}</div><strong>{value}</strong><small>{hint}</small></article>;
}

function BreakdownTable({ title, rows, labelFn }: { title: string; rows: AnalyticsBucket[]; labelFn: (key: string) => string }) {
  return <div className="card-panel">
    <div className="card-head"><h3>{title}</h3><small>{rows.length} group(s)</small></div>
    <div className="table-scroll">
      <table className="analytics-table">
        <thead><tr><th>Segment</th><th>Total</th><th>Rescued</th><th>RTO</th><th>Rescue %</th><th>Avg msgs</th><th>Median TTR</th></tr></thead>
        <tbody>
          {rows.map((r) => <tr key={r.key}>
            <td><strong>{labelFn(r.key)}</strong></td>
            <td>{r.total}</td>
            <td>{r.rescued}</td>
            <td>{r.rto_confirmed}</td>
            <td><div className="inline-bar"><div className="bar-track"><div className="bar-fill" style={{ width: `${r.rescue_rate_pct}%` }} /></div><span>{r.rescue_rate_pct}%</span></div></td>
            <td>{r.avg_messages}</td>
            <td>{r.median_ttr_minutes == null ? "—" : `${r.median_ttr_minutes}m`}</td>
          </tr>)}
          {!rows.length && <tr><td colSpan={7} style={{ textAlign: "center", color: "#98a29c" }}>No data yet</td></tr>}
        </tbody>
      </table>
    </div>
  </div>;
}

function ConversationRow({ item, active, onClick }: { item: Conversation; active: boolean; onClick: () => void }) {
  const badge = item.takeover ? "HUMAN"
    : item.opted_out ? "OPT-OUT"
      : item.state === "resolved" ? "DONE"
        : item.state === "handed_to_ops" ? "ESCALATED"
          : (item.cod_amount && item.cod_amount >= 1500) ? `₹${item.cod_amount}`
            : item.language.toUpperCase();
  const badgeClass = item.takeover ? "human"
    : item.state === "resolved" ? "done"
      : (item.state === "handed_to_ops" || item.opted_out) ? "urgent" : "";
  return <button className={`conversation-row ${active ? "selected" : ""}`} onClick={onClick}>
    <span className="avatar avatar-list">{initials(item.customer_name)}</span><span className="row-content">
      <span className="row-title"><b>{item.customer_name}</b><time>{when(item.updated_at)}</time></span>
      <span className="row-subtitle">{item.awb} <span>·</span> {reasonLabels[item.reason_code] || humanize(item.reason_code)}{item.reminder_sent ? " · Reminded" : ""}</span>
      <span className="row-preview">{item.last_message || humanize(item.state)}</span>
    </span><span className={`row-state ${badgeClass}`}>{badge}</span>
  </button>;
}

function ChatBubble({ message }: { message: Message }) {
  const own = message.sender !== "customer";
  return <div className={`chat-line ${own ? "outgoing" : "incoming"}`}><div className={`bubble ${own ? "bubble-out" : "bubble-in"}`}><span className="bubble-sender">{message.sender === "assistant" ? <><Bot size={12} /> Dellivery assistant</> : message.sender === "human" ? <><UserRound size={12} /> Operations</> : "Customer"}</span><p>{message.text}</p><time>{when(message.created_at)}</time></div></div>;
}

function StatePill({ state }: { state: string }) {
  return <span className={`state-pill ${state === "resolved" ? "resolved" : state === "human" ? "human" : state === "opted_out" ? "opted" : ""}`}><span />{humanize(state)}</span>;
}

function initials(name: string) {
  return name.split(/\s+/).slice(0, 2).map((part) => part[0] || "").join("").toUpperCase() || "CU";
}

export default App;
