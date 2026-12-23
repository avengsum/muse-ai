import { useEffect } from "react";
import { ActivityIndicator, Platform, Text, View } from "react-native";
import { router, useLocalSearchParams } from "expo-router";
import { useAppTheme } from "../../context/ThemeContext";

export default function SwiggyCallbackScreen() {
  const { colors } = useAppTheme();
  const { status } = useLocalSearchParams();

  useEffect(() => {
    if (Platform.OS === "web" && typeof window !== "undefined" && window.opener && !window.opener.closed) {
      window.close();
      return;
    }
    const timer = setTimeout(() => {
      router.replace("/tools");
    }, 300);
    return () => clearTimeout(timer);
  }, [status]);

  return (
    <View
      style={{
        flex: 1,
        alignItems: "center",
        justifyContent: "center",
        backgroundColor: colors.background,
        gap: 12,
      }}
    >
      <ActivityIndicator size="large" color={colors.primary} />
      <Text style={{ color: colors.text, fontSize: 15, fontWeight: "600" }}>
        {status === "cancelled"
          ? "Swiggy authorization cancelled..."
          : status === "error" || status === "expired"
          ? "Swiggy authorization failed..."
          : "Swiggy connected! Returning to Tools..."}
      </Text>
    </View>
  );
}
