import {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react";
import { AppState, Platform } from "react-native";
import AsyncStorage from "@react-native-async-storage/async-storage";
import * as Linking from "expo-linking";
import * as WebBrowser from "expo-web-browser";

import {
  isSupabaseConfigured,
  supabase,
} from "../lib/supabase";


WebBrowser.maybeCompleteAuthSession();


const AuthContext = createContext(null);

const pendingCodeExchanges = new Map();
const completedCodeExchanges = new Set();


function getParameter(parsedUrl, key) {
  const queryParameters = parsedUrl.searchParams;
  const hashParameters = new URLSearchParams(
    parsedUrl.hash.replace(/^#/, "")
  );

  return (
    queryParameters.get(key) ||
    hashParameters.get(key) ||
    null
  );
}


async function exchangeCodeForSessionOnce(code, flowId) {
  if (completedCodeExchanges.has(code)) {
    const { data, error } = await supabase.auth.getSession();

    if (error) {
      throw error;
    }

    return data.session;
  }

  const existingExchange = pendingCodeExchanges.get(code);

  if (existingExchange) {
    return existingExchange;
  }

  const exchange = (async () => {
    const { data, error } =
      await supabase.auth.exchangeCodeForSession(
        code,
        flowId ? { flowId } : undefined
      );

    if (error) {
      throw error;
    }

    completedCodeExchanges.add(code);
    return data.session;
  })();

  pendingCodeExchanges.set(code, exchange);

  try {
    return await exchange;
  } finally {
    if (pendingCodeExchanges.get(code) === exchange) {
      pendingCodeExchanges.delete(code);
    }
  }
}


async function createSessionFromUrl(url) {
  const parsedUrl = new URL(url);
  const errorDescription = getParameter(
    parsedUrl,
    "error_description"
  );

  if (errorDescription) {
    throw new Error(
      decodeURIComponent(errorDescription.replace(/\+/g, " "))
    );
  }

  const code = getParameter(parsedUrl, "code");

  if (code) {
    const flowId = getParameter(parsedUrl, "sb_flow_id");
    return exchangeCodeForSessionOnce(code, flowId);
  }

  const accessToken = getParameter(
    parsedUrl,
    "access_token"
  );
  const refreshToken = getParameter(
    parsedUrl,
    "refresh_token"
  );

  if (!accessToken || !refreshToken) {
    return null;
  }

  const { data, error } = await supabase.auth.setSession({
    access_token: accessToken,
    refresh_token: refreshToken,
  });

  if (error) {
    throw error;
  }

  return data.session;
}


function hasAuthCallbackParameters(url) {
  const parsedUrl = new URL(url);

  return Boolean(
    getParameter(parsedUrl, "code") ||
    getParameter(parsedUrl, "access_token") ||
    getParameter(parsedUrl, "refresh_token") ||
    getParameter(parsedUrl, "error") ||
    getParameter(parsedUrl, "error_description")
  );
}


function getRedirectUrl() {
  if (Platform.OS === "web") {
    return `${window.location.origin}/`;
  }

  return Linking.createURL("/");
}


export function AuthProvider({ children }) {
  const [session, setSession] = useState(null);
  const [isLoading, setIsLoading] = useState(Boolean(supabase));
  const [authError, setAuthError] = useState("");
  const signInPromiseRef = useRef(null);

  useEffect(() => {
    if (!supabase) {
      return undefined;
    }

    let isMounted = true;

    const {
      data: { subscription },
    } = supabase.auth.onAuthStateChange(
      (_event, nextSession) => {
        if (isMounted) {
          setSession(nextSession);
        }
      }
    );

    async function initializeAuth() {
      try {
        if (Platform.OS === "web") {
          const callbackUrl = window.location.href;
          const hasAuthCallback = hasAuthCallbackParameters(callbackUrl);

          if (hasAuthCallback) {
            try {
              await createSessionFromUrl(callbackUrl);
            } finally {
              window.history.replaceState(
                {},
                document.title,
                window.location.pathname
              );
            }
          }
        } else {
          const initialUrl = await Linking.getInitialURL();
          if (
            initialUrl &&
            (initialUrl.includes("code=") || initialUrl.includes("access_token="))
          ) {
            await createSessionFromUrl(initialUrl);
          }
        }

        const { data, error } =
          await supabase.auth.getSession();

        if (error) {
          throw error;
        }

        if (isMounted) {
          setSession(data.session);
          setAuthError("");
        }
      } catch (error) {
        if (isMounted) {
          setSession(null);
          setAuthError(
            error.message || "Google sign-in failed"
          );
        }
      } finally {
        if (isMounted) {
          setIsLoading(false);
        }
      }
    }

    initializeAuth();

    const urlSubscription =
      Platform.OS !== "web"
        ? Linking.addEventListener("url", async ({ url }) => {
            if (
              url &&
              (url.includes("code=") || url.includes("access_token="))
            ) {
              try {
                const nextSession = await createSessionFromUrl(url);
                if (isMounted && nextSession) {
                  setSession(nextSession);
                  setAuthError("");
                }
              } catch (err) {
                if (isMounted) {
                  setAuthError(err.message || "Google sign-in failed");
                }
              }
            }
          })
        : null;
    const appStateSubscription =
      Platform.OS !== "web"
        ? AppState.addEventListener("change", (state) => {
            if (state === "active") {
              supabase.auth.startAutoRefresh();
            } else {
              supabase.auth.stopAutoRefresh();
            }
          })
        : null;

    return () => {
      isMounted = false;
      subscription.unsubscribe();
      appStateSubscription?.remove();
      urlSubscription?.remove();
    };
  }, []);

  async function signInWithGoogle() {
    if (!supabase) {
      throw new Error(
        "Add your Supabase project values to .env first"
      );
    }

    if (signInPromiseRef.current) {
      return signInPromiseRef.current;
    }

    const signInPromise = (async () => {
      setAuthError("");

      const redirectTo = getRedirectUrl();

      const { data, error } =
        await supabase.auth.signInWithOAuth({
          provider: "google",
          options: {
            redirectTo,
            skipBrowserRedirect: Platform.OS !== "web",
          },
        });

      if (error) {
        setAuthError(error.message);
        throw error;
      }

      if (Platform.OS === "web") {
        return;
      }

      const result = await WebBrowser.openAuthSessionAsync(
        data.url,
        redirectTo
      );

      if (result.type === "success") {
        const nextSession = await createSessionFromUrl(
          result.url
        );

        if (nextSession) {
          setSession(nextSession);
        }
      }
    })();

    signInPromiseRef.current = signInPromise;

    try {
      return await signInPromise;
    } finally {
      if (signInPromiseRef.current === signInPromise) {
        signInPromiseRef.current = null;
      }
    }
  }

  async function signOut() {
    setAuthError("");
    setSession(null);

    try {
      await AsyncStorage.removeItem("cooper_active_conversation_id");
    } catch {
      // Ignore storage error
    }

    if (supabase) {
      try {
        await supabase.auth.signOut({ scope: "local" });
      } catch {
        // Ignore network errors during sign-out
      }
    }

  }

  return (
    <AuthContext.Provider
      value={{
        session,
        user: session?.user || null,
        isLoading,
        isConfigured: isSupabaseConfigured,
        authError,
        signInWithGoogle,
        signOut,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}


export function useAuth() {
  const context = useContext(AuthContext);

  if (!context) {
    throw new Error(
      "useAuth must be used inside AuthProvider"
    );
  }

  return context;
}
