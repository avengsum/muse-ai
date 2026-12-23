import { useCallback, useEffect, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import * as Linking from "expo-linking";
import * as Sharing from "expo-sharing";
import * as WebBrowser from "expo-web-browser";
import { Directory, File, Paths } from "expo-file-system";
import { router, useLocalSearchParams } from "expo-router";
import { SafeAreaView } from "react-native-safe-area-context";
import Svg, { Rect, Text as SvgText } from "react-native-svg";

import { useConversation } from "../context/ConversationContext";
import * as api from "../services/api";

const THEME_PALETTES = {
  midnight_ember: { bg: "#170F24", card: "#291628", accent: "#F97316", pill: "rgba(249,115,22,0.18)" },
  cobalt_pulse: { bg: "#0B152C", card: "#16305E", accent: "#38BDF8", pill: "rgba(56,189,248,0.18)" },
  emerald_focus: { bg: "#071D18", card: "#0E4234", accent: "#34D399", pill: "rgba(52,211,153,0.18)" },
  violet_night: { bg: "#180E2E", card: "#351A57", accent: "#C084FC", pill: "rgba(192,132,252,0.18)" },
  crimson_rush: { bg: "#200B14", card: "#4E1226", accent: "#FB7185", pill: "rgba(251,113,133,0.18)" },
};

function WrappedMiniChart({ viz, accent }) {
  if (!viz || !Array.isArray(viz.values) || viz.values.length === 0) {
    return null;
  }
  const labels = Array.isArray(viz.labels) ? viz.labels : [];
  const values = viz.values.map((v) => Math.max(0, Number(v) || 0));
  const maxVal = Math.max(...values, 1);
  const hiIdx =
    typeof viz.highlight_index === "number"
      ? viz.highlight_index
      : values.indexOf(Math.max(...values));

  const svgWidth = 300;
  const svgHeight = 108;
  const barAreaH = 74;
  const slotW = svgWidth / values.length;
  const barW = Math.min(34, Math.max(12, slotW * 0.56));

  return (
    <View style={styles.vizBox}>
      <Svg width="100%" height={svgHeight} viewBox={`0 0 ${svgWidth} ${svgHeight}`}>
        {values.map((val, idx) => {
          const h = Math.max(8, (val / maxVal) * barAreaH);
          const x = idx * slotW + (slotW - barW) / 2;
          const y = 8 + (barAreaH - h);
          const isHi = idx === hiIdx;
          return (
            <Rect
              key={`bar-${idx}`}
              x={x}
              y={y}
              width={barW}
              height={h}
              rx={6}
              fill={isHi ? accent : "rgba(255,255,255,0.28)"}
            />
          );
        })}
        {labels.slice(0, values.length).map((lbl, idx) => (
          <SvgText
            key={`lbl-${idx}`}
            x={idx * slotW + slotW / 2}
            y={101}
            fontSize="10"
            fontWeight="700"
            fill="rgba(226,232,240,0.8)"
            textAnchor="middle"
          >
            {String(lbl).slice(0, 6)}
          </SvgText>
        ))}
      </Svg>
    </View>
  );
}

export default function WrappedStoryScreen() {
  const { report_id: routeReportId } = useLocalSearchParams();
  const { agentName = "Cooper", setConversationId } = useConversation();

  const [report, setReport] = useState(null);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [connectingGmail, setConnectingGmail] = useState(false);
  const [sharingFmt, setSharingFmt] = useState(null);
  const [cardIndex, setCardIndex] = useState(0);
  const [blurAmounts, setBlurAmounts] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");

  const loadWrapped = useCallback(async (forceGenerate = false) => {
    setErrorMsg("");
    try {
      let data = forceGenerate
        ? await api.generateWrapped({ force: true })
        : await api.getLatestWrapped();

      const targetId = Array.isArray(routeReportId) ? routeReportId[0] : routeReportId;
      if (targetId && (!data || data.id !== targetId) && !forceGenerate) {
        const list = await api.getWrappedReports().catch(() => []);
        const match = Array.isArray(list) ? list.find((r) => r.id === targetId) : null;
        if (match) data = match;
      }

      if (data && data.gmail_connected && data.status === "empty" && !forceGenerate) {
        setGenerating(true);
        data = await api.generateWrapped({ force: false });
      }
      setReport(data);
      setCardIndex(0);
    } catch (err) {
      setErrorMsg(err.message || "Could not load your Spend & Habit Recap");
    } finally {
      setLoading(false);
      setGenerating(false);
    }
  }, [routeReportId]);

  useEffect(() => {
    const timer = setTimeout(() => {
      loadWrapped(false);
    }, 0);
    return () => clearTimeout(timer);
  }, [loadWrapped]);

  async function handleConnectGmail() {
    if (connectingGmail) return;
    setConnectingGmail(true);
    setErrorMsg("");
    try {
      const callbackUrl = Linking.createURL("/wrapped");
      const conn = await api.connectTool("gmail", callbackUrl);
      if (Platform.OS === "web") {
        window.location.assign(conn.redirect_url);
        return;
      }
      const res = await WebBrowser.openAuthSessionAsync(conn.redirect_url, callbackUrl);
      if (res.type === "success") {
        setGenerating(true);
        const fresh = await api.generateWrapped({ force: true });
        setReport(fresh);
        setCardIndex(0);
      }
    } catch (err) {
      setErrorMsg(err.message || "Could not connect Gmail");
    } finally {
      setConnectingGmail(false);
      setGenerating(false);
    }
  }

  async function handleShare(fmt) {
    if (!report?.id || sharingFmt) return;
    setSharingFmt(fmt);
    try {
      const filename = `spend-habit-recap-${cardIndex + 1}-${fmt}${blurAmounts ? "-blurred" : ""}.png`;

      if (Platform.OS === "web") {
        const blob = await api.fetchWrappedCardBlob(report.id, cardIndex, {
          format: fmt,
          blur: blurAmounts,
        });
        const file = typeof window.File === "function" ? new window.File([blob], filename, { type: "image/png" }) : null;
        if (file && navigator.canShare && navigator.canShare({ files: [file] })) {
          await navigator.share({
            files: [file],
            title: `${agentName} Spend & Habit Recap`,
          });
        } else {
          const objUrl = URL.createObjectURL(blob);
          const anchor = document.createElement("a");
          anchor.href = objUrl;
          anchor.download = filename;
          document.body.appendChild(anchor);
          anchor.click();
          anchor.remove();
          URL.revokeObjectURL(objUrl);
        }
        return;
      }

      const { url, headers } = await api.getWrappedCardImageSpec(report.id, cardIndex, {
        format: fmt,
        blur: blurAmounts,
      });
      const cacheDir = new Directory(Paths.cache, "wrapped");
      cacheDir.create({ intermediates: true, idempotent: true });
      const targetFile = new File(cacheDir, filename);
      const downloaded = await File.downloadFileAsync(url, targetFile, {
        headers,
        idempotent: true,
      });
      if (await Sharing.isAvailableAsync()) {
        await Sharing.shareAsync(downloaded.uri, {
          mimeType: "image/png",
          UTI: "public.png",
          dialogTitle: `Share to ${fmt === "story" ? "IG / WhatsApp Story" : "X"}`,
        });
      } else {
        Alert.alert("Saved", `Card saved to ${downloaded.uri}`);
      }
    } catch (err) {
      if (err?.name !== "AbortError") {
        Alert.alert("Share failed", err.message || "Could not export Recap image");
      }
    } finally {
      setSharingFmt(null);
    }
  }

  function handleAskCooper() {
    const cards = report?.cards || [];
    const current = cards[cardIndex];
    const prompt = current
      ? `Break down my Spend & Habit Recap card "${current.kicker}: ${current.headline}" and show me the exact details behind it.`
      : "Show me the full breakdown of my Spend & Habit Recap.";
    setConversationId(null);
    router.navigate({
      pathname: "/(tabs)/chat",
      params: { prefill: prompt, new_chat: String(Date.now()) },
    });
  }

  function handleClose() {
    if (router.canGoBack()) {
      router.back();
    } else {
      router.replace("/(tabs)/feed");
    }
  }

  if (loading || generating) {
    return (
      <SafeAreaView style={[styles.root, styles.centered]}>
        <ActivityIndicator size="large" color="#F97316" />
        <Text style={styles.loadingTitle}>
          {generating ? `${agentName} is analyzing your Gmail in Python...` : "Loading Spend & Habit Recap..."}
        </Text>
      </SafeAreaView>
    );
  }

  if (!report?.gmail_connected || report?.status === "gmail_not_connected") {
    return (
      <SafeAreaView style={styles.root}>
        <View style={styles.topHeader}>
          <Text style={styles.brandText}>{agentName.toUpperCase()} • SPEND & HABIT RECAP</Text>
          <Pressable style={styles.closeIconBtn} onPress={handleClose}>
            <Ionicons name="close" size={22} color="#F8FAFC" />
          </Pressable>
        </View>
        <View style={[styles.centered, { paddingHorizontal: 28 }]}>
          <View style={styles.gateIcon}>
            <Ionicons name="mail-outline" size={34} color="#EA4335" />
          </View>
          <Text style={styles.gateTitle}>Connect Gmail for Your Spend & Habit Recap</Text>
          <Text style={styles.gateBody}>
            {agentName} reads your food/order receipts, meeting invites, and email rhythm in Python to build 4–5 shareable story cards.
          </Text>
          {Boolean(errorMsg) && <Text style={styles.errText}>{errorMsg}</Text>}
          <Pressable style={styles.connectBtn} onPress={handleConnectGmail} disabled={connectingGmail}>
            {connectingGmail ? (
              <ActivityIndicator size="small" color="#FFFFFF" />
            ) : (
              <>
                <Ionicons name="link-outline" size={18} color="#FFFFFF" />
                <Text style={styles.connectBtnText}>Connect Gmail & Generate</Text>
              </>
            )}
          </Pressable>
        </View>
      </SafeAreaView>
    );
  }

  const cards = Array.isArray(report?.cards) ? report.cards : [];
  if (cards.length === 0) {
    return (
      <SafeAreaView style={styles.root}>
        <View style={styles.topHeader}>
          <Text style={styles.brandText}>{agentName.toUpperCase()} • SPEND & HABIT RECAP</Text>
          <Pressable style={styles.closeIconBtn} onPress={handleClose}>
            <Ionicons name="close" size={22} color="#F8FAFC" />
          </Pressable>
        </View>
        <View style={[styles.centered, { paddingHorizontal: 28 }]}>
          <Ionicons name="sparkles-outline" size={36} color="#F97316" />
          <Text style={styles.gateTitle}>{report?.persona_title || "Not Enough Activity in This Window"}</Text>
          <Text style={styles.gateBody}>
            {errorMsg || report?.error || "Check back after a few more receipts or emails arrive in Gmail."}
          </Text>
          <Pressable style={styles.connectBtn} onPress={() => loadWrapped(true)}>
            <Ionicons name="refresh" size={17} color="#FFFFFF" />
            <Text style={styles.connectBtnText}>Try Generating Again</Text>
          </Pressable>
        </View>
      </SafeAreaView>
    );
  }

  const currentCard = cards[Math.min(cardIndex, cards.length - 1)];
  const palette = THEME_PALETTES[currentCard.theme] || THEME_PALETTES.midnight_ember;
  const displayStat = blurAmounts ? currentCard.masked_hero_stat : currentCard.hero_stat;
  const displayHeadline = blurAmounts ? currentCard.masked_headline : currentCard.headline;
  const displaySubtext = blurAmounts ? currentCard.masked_subtext : currentCard.subtext;
  const statIsSensitive = blurAmounts && currentCard.hero_stat !== currentCard.masked_hero_stat;

  return (
    <SafeAreaView style={[styles.root, { backgroundColor: palette.bg }]}>
      <View style={styles.progressRow}>
        {cards.map((c, idx) => (
          <Pressable
            key={c.id || idx}
            style={styles.progressTrack}
            onPress={() => setCardIndex(idx)}
          >
            <View
              style={[
                styles.progressFill,
                {
                  backgroundColor: idx <= cardIndex ? "#FFFFFF" : "rgba(255,255,255,0.28)",
                },
              ]}
            />
          </Pressable>
        ))}
      </View>

      <View style={styles.topHeader}>
        <View style={{ flex: 1 }}>
          <Text style={styles.brandText}>
            SPEND & HABIT RECAP • {String(report.period_label || "RECENT").toUpperCase()}
          </Text>
          <Text style={styles.personaMini} numberOfLines={1}>
            {report.persona_title}
          </Text>
        </View>

        <Pressable
          style={[
            styles.blurPill,
            blurAmounts && { backgroundColor: palette.accent, borderColor: palette.accent },
          ]}
          onPress={() => setBlurAmounts((prev) => !prev)}
        >
          <Ionicons
            name={blurAmounts ? "eye-off" : "eye-outline"}
            size={15}
            color="#FFFFFF"
          />
          <Text style={styles.blurPillText}>
            {blurAmounts ? "Amounts Blurred" : "Blur ₹"}
          </Text>
        </Pressable>

        <Pressable style={styles.closeIconBtn} onPress={handleClose}>
          <Ionicons name="close" size={21} color="#F8FAFC" />
        </Pressable>
      </View>

      <View style={styles.stageWrap}>
        <ScrollView
          contentContainerStyle={[styles.cardCanvas, { backgroundColor: palette.card }]}
          showsVerticalScrollIndicator={false}
        >
          <View style={[styles.kickerPill, { backgroundColor: palette.pill }]}>
            <Text style={[styles.kickerText, { color: palette.accent }]}>
              {currentCard.kicker}
            </Text>
          </View>

          <View style={statIsSensitive ? styles.frostedStatBox : null}>
            <Text style={styles.heroStat}>{displayStat}</Text>
          </View>
          <Text style={styles.heroStatLabel}>{currentCard.hero_stat_label}</Text>

          <Text style={styles.headline}>{displayHeadline}</Text>
          <Text style={styles.subtext}>{displaySubtext}</Text>

          <WrappedMiniChart viz={currentCard.viz} accent={palette.accent} />

          <View style={styles.metaFooter}>
            <Text style={styles.metaText}>
              {report.computed_in === "e2b" ? "Crunched in E2B Python Sandbox" : "Crunched in Python"} • {(report.sources_used || ["gmail"]).join(" + ")}
            </Text>
            <View style={styles.navArrows}>
              <Pressable
                style={[styles.navArrowBtn, cardIndex === 0 && { opacity: 0.35 }]}
                disabled={cardIndex === 0}
                onPress={() => setCardIndex((i) => Math.max(0, i - 1))}
              >
                <Ionicons name="chevron-back" size={18} color="#FFFFFF" />
              </Pressable>
              <Text style={styles.pageIndicator}>
                {cardIndex + 1} / {cards.length}
              </Text>
              <Pressable
                style={[styles.navArrowBtn, cardIndex === cards.length - 1 && { opacity: 0.35 }]}
                disabled={cardIndex === cards.length - 1}
                onPress={() => setCardIndex((i) => Math.min(cards.length - 1, i + 1))}
              >
                <Ionicons name="chevron-forward" size={18} color="#FFFFFF" />
              </Pressable>
            </View>
          </View>
        </ScrollView>
      </View>

      <View style={styles.bottomDock}>
        <Pressable
          style={[styles.sharePrimaryBtn, { backgroundColor: palette.accent }]}
          onPress={() => handleShare("story")}
          disabled={Boolean(sharingFmt)}
        >
          {sharingFmt === "story" ? (
            <ActivityIndicator size="small" color="#FFFFFF" />
          ) : (
            <>
              <Ionicons name="share-social-outline" size={17} color="#FFFFFF" />
              <Text style={styles.shareBtnText}>
                {blurAmounts ? "Blur & Share Story (9:16)" : "IG / WhatsApp (9:16)"}
              </Text>
            </>
          )}
        </Pressable>

        <Pressable
          style={styles.shareSecondaryBtn}
          onPress={() => handleShare("x")}
          disabled={Boolean(sharingFmt)}
        >
          {sharingFmt === "x" ? (
            <ActivityIndicator size="small" color="#FFFFFF" />
          ) : (
            <Text style={styles.shareSecondaryText}>X (16:9)</Text>
          )}
        </Pressable>

        <Pressable style={styles.askBtn} onPress={handleAskCooper}>
          <Ionicons name="chatbubble-ellipses-outline" size={18} color="#FFFFFF" />
        </Pressable>
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: "#0F172A" },
  centered: { flex: 1, alignItems: "center", justifyContent: "center" },
  loadingTitle: { marginTop: 16, color: "#E2E8F0", fontSize: 15, fontWeight: "700", textAlign: "center" },
  progressRow: { flexDirection: "row", gap: 6, paddingHorizontal: 16, paddingTop: 10 },
  progressTrack: { flex: 1, paddingVertical: 6 },
  progressFill: { height: 3.5, borderRadius: 2 },
  topHeader: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    paddingHorizontal: 16,
    paddingVertical: 10,
  },
  brandText: { color: "rgba(248,250,252,0.75)", fontSize: 11, fontWeight: "800", letterSpacing: 0.8 },
  personaMini: { color: "#FFFFFF", fontSize: 14, fontWeight: "700", marginTop: 2 },
  blurPill: {
    flexDirection: "row",
    alignItems: "center",
    gap: 5,
    paddingHorizontal: 11,
    paddingVertical: 7,
    borderRadius: 20,
    borderWidth: 1,
    borderColor: "rgba(255,255,255,0.28)",
    backgroundColor: "rgba(255,255,255,0.10)",
  },
  blurPillText: { color: "#FFFFFF", fontSize: 12, fontWeight: "700" },
  closeIconBtn: {
    width: 36,
    height: 36,
    borderRadius: 18,
    alignItems: "center",
    justifyContent: "center",
    backgroundColor: "rgba(255,255,255,0.12)",
  },
  stageWrap: { flex: 1, paddingHorizontal: 16, paddingBottom: 10 },
  cardCanvas: {
    flexGrow: 1,
    borderRadius: 26,
    padding: 22,
    borderWidth: 1,
    borderColor: "rgba(255,255,255,0.14)",
    justifyContent: "space-between",
  },
  kickerPill: { alignSelf: "flex-start", paddingHorizontal: 11, paddingVertical: 5, borderRadius: 9 },
  kickerText: { fontSize: 11, fontWeight: "800", letterSpacing: 0.8 },
  frostedStatBox: {
    alignSelf: "flex-start",
    marginTop: 12,
    paddingHorizontal: 14,
    paddingVertical: 4,
    borderRadius: 14,
    backgroundColor: "rgba(255,255,255,0.16)",
    borderWidth: 1,
    borderColor: "rgba(255,255,255,0.32)",
  },
  heroStat: { marginTop: 14, color: "#FFFFFF", fontSize: 44, fontWeight: "900", letterSpacing: -1 },
  heroStatLabel: { marginTop: 4, color: "rgba(226,232,240,0.8)", fontSize: 14, fontWeight: "600" },
  headline: { marginTop: 22, color: "#FFFFFF", fontSize: 23, lineHeight: 30, fontWeight: "800" },
  subtext: { marginTop: 10, color: "rgba(226,232,240,0.85)", fontSize: 15, lineHeight: 22 },
  vizBox: {
    marginTop: 20,
    padding: 12,
    borderRadius: 18,
    backgroundColor: "rgba(0,0,0,0.22)",
    borderWidth: 1,
    borderColor: "rgba(255,255,255,0.1)",
  },
  metaFooter: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    marginTop: 18,
    paddingTop: 12,
    borderTopWidth: 1,
    borderTopColor: "rgba(255,255,255,0.12)",
  },
  metaText: { color: "rgba(226,232,240,0.62)", fontSize: 11, fontWeight: "600", flex: 1 },
  navArrows: { flexDirection: "row", alignItems: "center", gap: 6 },
  navArrowBtn: {
    width: 30,
    height: 30,
    borderRadius: 15,
    alignItems: "center",
    justifyContent: "center",
    backgroundColor: "rgba(255,255,255,0.14)",
  },
  pageIndicator: { color: "#FFFFFF", fontSize: 12, fontWeight: "700", minWidth: 34, textAlign: "center" },
  bottomDock: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    paddingHorizontal: 16,
    paddingBottom: 14,
  },
  sharePrimaryBtn: {
    flex: 1,
    height: 48,
    borderRadius: 14,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    gap: 7,
  },
  shareBtnText: { color: "#FFFFFF", fontSize: 13.5, fontWeight: "800" },
  shareSecondaryBtn: {
    height: 48,
    paddingHorizontal: 15,
    borderRadius: 14,
    alignItems: "center",
    justifyContent: "center",
    backgroundColor: "rgba(255,255,255,0.16)",
  },
  shareSecondaryText: { color: "#FFFFFF", fontSize: 13, fontWeight: "800" },
  askBtn: {
    width: 48,
    height: 48,
    borderRadius: 14,
    alignItems: "center",
    justifyContent: "center",
    backgroundColor: "rgba(255,255,255,0.16)",
  },
  gateIcon: {
    width: 68,
    height: 68,
    borderRadius: 20,
    backgroundColor: "rgba(234,67,53,0.15)",
    alignItems: "center",
    justifyContent: "center",
    marginBottom: 16,
  },
  gateTitle: { color: "#FFFFFF", fontSize: 22, fontWeight: "800", textAlign: "center" },
  gateBody: { marginTop: 10, color: "#94A3B8", fontSize: 14.5, lineHeight: 21, textAlign: "center" },
  errText: { marginTop: 10, color: "#F87171", fontSize: 13, textAlign: "center" },
  connectBtn: {
    marginTop: 22,
    height: 48,
    paddingHorizontal: 22,
    borderRadius: 14,
    backgroundColor: "#2563EB",
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
  },
  connectBtnText: { color: "#FFFFFF", fontSize: 14.5, fontWeight: "800" },
});
