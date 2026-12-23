import { Ionicons } from "@expo/vector-icons";
import { useEffect, useState } from "react";
import {
  Animated,
  PanResponder,
  Platform,
  Pressable,
  StyleSheet,
  View,
} from "react-native";

const DELETE_ACTION_WIDTH = 82;
const SNAP_OPEN_THRESHOLD = -36;
const SWIPE_DELETE_THRESHOLD = -150;

export default function SwipeToDeleteRow({
  children,
  onDelete,
  style,
  borderRadius = 12,
}) {
  const [translateX] = useState(() => new Animated.Value(0));

  const [gesture] = useState(() => {
    let offset = 0;
    let deleting = false;
    let onDeleteCb = null;

    function snapTo(toValue) {
      offset = toValue;
      Animated.spring(translateX, {
        toValue,
        useNativeDriver: Platform.OS !== "web",
        bounciness: 0,
        speed: 22,
      }).start();
    }

    function triggerDelete() {
      if (deleting) return;
      deleting = true;
      Animated.timing(translateX, {
        toValue: -360,
        duration: 160,
        useNativeDriver: Platform.OS !== "web",
      }).start(() => {
        if (onDeleteCb) {
          onDeleteCb();
        }
      });
    }

    const responder = PanResponder.create({
      onMoveShouldSetPanResponder: (_, gs) =>
        Math.abs(gs.dx) > 10 &&
        Math.abs(gs.dx) > Math.abs(gs.dy) * 1.25 &&
        (gs.dx < 0 || offset < 0),
      onMoveShouldSetPanResponderCapture: (_, gs) =>
        Math.abs(gs.dx) > 12 &&
        Math.abs(gs.dx) > Math.abs(gs.dy) * 1.4 &&
        (gs.dx < 0 || offset < 0),
      onPanResponderMove: (_, gs) => {
        const next = Math.min(
          0,
          Math.max(-DELETE_ACTION_WIDTH * 2, offset + gs.dx)
        );
        translateX.setValue(next);
      },
      onPanResponderRelease: (_, gs) => {
        const finalX = offset + gs.dx;
        if (
          finalX <= SWIPE_DELETE_THRESHOLD ||
          (gs.vx < -0.75 && finalX < -55)
        ) {
          triggerDelete();
          return;
        }
        snapTo(finalX <= SNAP_OPEN_THRESHOLD ? -DELETE_ACTION_WIDTH : 0);
      },
      onPanResponderTerminate: () => {
        snapTo(offset < SNAP_OPEN_THRESHOLD ? -DELETE_ACTION_WIDTH : 0);
      },
      onPanResponderTerminationRequest: () => false,
    });

    return {
      panHandlers: responder.panHandlers,
      triggerDelete,
      setOnDelete: (fn) => {
        onDeleteCb = fn;
      },
    };
  });

  useEffect(() => {
    gesture.setOnDelete(onDelete);
  }, [gesture, onDelete]);

  const actionOpacity = translateX.interpolate({
    inputRange: [-DELETE_ACTION_WIDTH, -12, 0],
    outputRange: [1, 0.85, 0],
    extrapolate: "clamp",
  });

  return (
    <View
      style={[
        styles.container,
        { borderRadius },
        Platform.OS === "web" ? styles.webNoSelect : null,
        style,
      ]}
    >
      <Animated.View style={[styles.deleteUnderlay, { opacity: actionOpacity }]}>
        <Pressable
          style={styles.deleteBtn}
          onPress={gesture.triggerDelete}
          accessibilityLabel="Delete item"
          accessibilityRole="button"
        >
          <Ionicons name="trash-outline" size={21} color="#FFFFFF" />
        </Pressable>
      </Animated.View>

      <Animated.View
        {...gesture.panHandlers}
        style={{ transform: [{ translateX }] }}
      >
        {children}
      </Animated.View>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    position: "relative",
    overflow: "hidden",
    marginHorizontal: 20,
    marginBottom: 8,
  },
  webNoSelect: {
    userSelect: "none",
  },
  deleteUnderlay: {
    position: "absolute",
    top: 0,
    right: 0,
    bottom: 0,
    width: DELETE_ACTION_WIDTH,
    backgroundColor: "#EF4444",
  },
  deleteBtn: {
    flex: 1,
    alignItems: "center",
    justifyContent: "center",
  },
});
