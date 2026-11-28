import React, { useEffect, useRef, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  FlatList,
  Image,
  ImageBackground,
  KeyboardAvoidingView,
  Linking,
  Modal,
  Platform,
  SafeAreaView,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from "react-native";
import MapView, { Circle as MapCircle, Marker } from "react-native-maps";
import { BlurView } from "expo-blur";
import * as Location from "expo-location";
import * as ImagePicker from "expo-image-picker";
import {
  RecordingPresets,
  requestRecordingPermissionsAsync,
  setAudioModeAsync,
  useAudioPlayer,
  useAudioRecorder,
} from "expo-audio";

const API_BASE =
  process.env.EXPO_PUBLIC_API_BASE_URL || "http://10.0.2.2:8000/api";

interface TagMediaItem {
  id: string;
  media_type: "IMAGE" | "AUDIO" | "VIDEO";
  file_url: string;
  caption: string;
}

interface Tag {
  id: string;
  title: string;
  teaser_hint: string;
  address_label: string;
  latitude: number;
  longitude: number;
  unlock_radius_meters: number;
  visibility: "TEASER" | "HIDDEN";
  recorded_year: number | null;
  is_creator: boolean;
  is_unlocked: boolean;
  distance_meters: number | null;
  can_unlock_now: boolean;
  story_text: string | null;
  media_items: TagMediaItem[];
  creator: {
    username: string;
    display_name: string;
  };
}

interface PickedMedia {
  uri: string;
  isVideo: boolean;
  fileName: string;
  mimeType: string;
}

function haversineMeters(
  lat1: number,
  lon1: number,
  lat2: number,
  lon2: number
): number {
  const toRad = (deg: number) => (deg * Math.PI) / 180;
  const R = 6371008.8;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)));
}

export default function App() {
  const [token, setToken] = useState<string | null>(null);
  const [refreshToken, setRefreshToken] = useState<string | null>(null);
  const [currentUser, setCurrentUser] = useState<any>(null);
  const [username, setUsername] = useState(__DEV__ ? "daughter" : "");
  const [password, setPassword] = useState(__DEV__ ? "locus123" : "");

  const [userCoords, setUserCoords] = useState<{
    latitude: number;
    longitude: number;
  }>({
    latitude: 38.8951,
    longitude: -77.0364,
  });

  const [droppedPin, setDroppedPin] = useState<{
    latitude: number;
    longitude: number;
  } | null>(null);

  const mapRef = useRef<MapView>(null);
  const hasCenteredMapRef = useRef(false);
  const simulatingLocationRef = useRef(false);
  const lastTagFetchRef = useRef<{ lat: number; lng: number; at: number } | null>(
    null
  );
  // Blurred snapshot of the map shown behind the recorder form (Android only).
  // On iOS, MKMapSnapshotter returns before map tiles load (a near-solid image),
  // so iOS instead blurs the live map through a transparent modal.
  const [recorderBgUri, setRecorderBgUri] = useState<string | null>(null);

  const openRecorder = async () => {
    if (Platform.OS === "ios") {
      setShowRecorderModal(true);
      return;
    }
    try {
      const uri = await mapRef.current?.takeSnapshot({
        format: "jpg",
        quality: 0.6,
        result: "file",
      });
      setRecorderBgUri(uri ?? null);
    } catch {
      setRecorderBgUri(null); // fall back to the plain dark background
    }
    setShowRecorderModal(true);
  };

  // New tags are recorded at the dropped pin when there is one, otherwise at the user's position.
  const tagCoords = droppedPin ?? userCoords;

  const [tags, setTags] = useState<Tag[]>([]);
  const [selectedTag, setSelectedTag] = useState<Tag | null>(null);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  // Field Recorder Modal State
  const [showRecorderModal, setShowRecorderModal] = useState(false);
  const [savingTag, setSavingTag] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [newHint, setNewHint] = useState("");
  const [newStory, setNewStory] = useState("");
  const [newRadius, setNewRadius] = useState("75");
  const [pickedMedia, setPickedMedia] = useState<PickedMedia | null>(null);
  const recorder = useAudioRecorder(RecordingPresets.HIGH_QUALITY);
  const [recording, setRecording] = useState(false);
  const [recordedAudioUri, setRecordedAudioUri] = useState<string | null>(null);
  // Hook-managed player: expo-audio releases it automatically on unmount.
  const player = useAudioPlayer();

  // Continuous GPS tracking so walking toward a pin updates coordinates in real time
  useEffect(() => {
    let subscription: Location.LocationSubscription | null = null;
    let cancelled = false;

    const startTracking = async () => {
      try {
        const { status } = await Location.requestForegroundPermissionsAsync();
        if (status !== "granted" || cancelled) return;

        const applyFix = (latitude: number, longitude: number) => {
          if (cancelled || simulatingLocationRef.current) return;
          setUserCoords({ latitude, longitude });
          if (!hasCenteredMapRef.current) {
            hasCenteredMapRef.current = true;
            mapRef.current?.animateToRegion(
              {
                latitude,
                longitude,
                latitudeDelta: 0.025,
                longitudeDelta: 0.025,
              },
              600
            );
          }
        };

        const initial = await Location.getCurrentPositionAsync({
          accuracy: Location.Accuracy.Balanced,
        });
        applyFix(initial.coords.latitude, initial.coords.longitude);

        subscription = await Location.watchPositionAsync(
          {
            accuracy: Location.Accuracy.High,
            timeInterval: 5000,
            distanceInterval: 10,
          },
          (loc) => applyFix(loc.coords.latitude, loc.coords.longitude)
        );
      } catch {
        // Fallback to demo coordinates in simulator
      }
    };

    startTracking();
    return () => {
      cancelled = true;
      subscription?.remove();
    };
  }, []);

  // Re-center map once when logged in if GPS already resolved before MapView mounted
  useEffect(() => {
    if (token && hasCenteredMapRef.current) {
      mapRef.current?.animateToRegion(
        {
          latitude: userCoords.latitude,
          longitude: userCoords.longitude,
          latitudeDelta: 0.025,
          longitudeDelta: 0.025,
        },
        500
      );
    }
  }, [token]);

  // Throttle automatic nearby tag fetches by distance (>=15m) or time (>=15s)
  useEffect(() => {
    if (!token) return;
    const prev = lastTagFetchRef.current;
    const now = Date.now();
    const movedEnough =
      !prev ||
      haversineMeters(
        prev.lat,
        prev.lng,
        userCoords.latitude,
        userCoords.longitude
      ) >= 15 ||
      now - prev.at >= 15000;
    if (movedEnough) {
      fetchNearbyTags(userCoords.latitude, userCoords.longitude);
    }
  }, [token, userCoords.latitude, userCoords.longitude]);

  const handleSignOut = () => {
    setToken(null);
    setRefreshToken(null);
    setCurrentUser(null);
    setTags([]);
    setSelectedTag(null);
    setDroppedPin(null);
    lastTagFetchRef.current = null;
    simulatingLocationRef.current = false;
  };

  const authorizedFetch = async (
    path: string,
    init: RequestInit = {},
    allowRetry = true
  ): Promise<Response> => {
    const headers: Record<string, string> = {
      ...(init.headers as Record<string, string>),
    };
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }

    const res = await fetch(`${API_BASE}${path}`, { ...init, headers });

    if (res.status === 401 && allowRetry && refreshToken) {
      try {
        const refreshRes = await fetch(`${API_BASE}/auth/refresh/`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh: refreshToken }),
        });
        if (refreshRes.ok) {
          const data = await refreshRes.json();
          if (data.access) {
            setToken(data.access);
            if (data.refresh) setRefreshToken(data.refresh);
            const retryHeaders = {
              ...headers,
              Authorization: `Bearer ${data.access}`,
            };
            return fetch(`${API_BASE}${path}`, {
              ...init,
              headers: retryHeaders,
            });
          }
        }
      } catch {
        // Fall through to sign-out
      }
      handleSignOut();
      Alert.alert("Session Expired", "Please sign in again.");
    }

    return res;
  };

  const signIn = async (u: string, p: string) => {
    setLoading(true);
    try {
      const res = await fetch(`${API_BASE}/auth/login/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: u, password: p }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || data.detail || "Sign in failed");
      lastTagFetchRef.current = null;
      setToken(data.access);
      setRefreshToken(data.refresh ?? null);
      setCurrentUser(data.user);
    } catch (err: any) {
      Alert.alert("Login Error", err.message);
    } finally {
      setLoading(false);
    }
  };

  const fetchNearbyTags = async (lat: number, lng: number) => {
    if (!token) return;
    lastTagFetchRef.current = { lat, lng, at: Date.now() };
    try {
      const res = await authorizedFetch(`/tags/?lat=${lat}&lng=${lng}`);
      const data = await res.json().catch(() => null);
      if (!res.ok || !Array.isArray(data)) {
        console.warn("Failed to load tags:", res.status, data);
        return;
      }
      setTags(data);
      setSelectedTag((prev) => {
        if (!prev) return null;
        return data.find((t: Tag) => t.id === prev.id) ?? prev;
      });
    } catch (err) {
      console.warn("Failed to load tags:", err);
    }
  };

  const handleRefresh = async () => {
    if (!token || refreshing) return;
    setRefreshing(true);
    try {
      let lat = userCoords.latitude;
      let lng = userCoords.longitude;
      if (!simulatingLocationRef.current) {
        try {
          const perm = await Location.getForegroundPermissionsAsync();
          if (perm.status === "granted") {
            const loc = await Location.getCurrentPositionAsync({
              accuracy: Location.Accuracy.Balanced,
            });
            lat = loc.coords.latitude;
            lng = loc.coords.longitude;
            setUserCoords({ latitude: lat, longitude: lng });
          }
        } catch {
          // Use last known coordinates if GPS lookup times out
        }
      }
      await fetchNearbyTags(lat, lng);
    } finally {
      setRefreshing(false);
    }
  };

  const handleUnlockTag = async (tag: Tag) => {
    if (!token) return;
    try {
      const res = await authorizedFetch(`/tags/${tag.id}/unlock/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          latitude: userCoords.latitude,
          longitude: userCoords.longitude,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        Alert.alert(
          "Still Locked 🔒",
          data.error || data.detail || "Walk closer to unlock!"
        );
        return;
      }
      Alert.alert(
        "Memory Unlocked! 🔓",
        `You stood within ${data.distance_meters}m of "${tag.title}". This memory is now permanently unlocked on your phone and the web portal!`
      );
      setSelectedTag(data.tag);
      fetchNearbyTags(userCoords.latitude, userCoords.longitude);
    } catch (err: any) {
      Alert.alert("Unlock Failed", err.message);
    }
  };

  // Field Audio Recording (expo-audio)
  const toggleVoiceRecording = async () => {
    try {
      if (recording) {
        await recorder.stop();
        setRecordedAudioUri(recorder.uri);
        setRecording(false);
        await setAudioModeAsync({
          allowsRecording: false,
          playsInSilentMode: true,
        });
        return;
      }
      const perm = await requestRecordingPermissionsAsync();
      if (!perm.granted) {
        Alert.alert(
          "Permission required",
          "Microphone permission is needed to record audio."
        );
        return;
      }
      await setAudioModeAsync({
        allowsRecording: true,
        playsInSilentMode: true,
      });
      await recorder.prepareToRecordAsync();
      recorder.record();
      setRecording(true);
    } catch (err: any) {
      setRecording(false);
      Alert.alert("Recording Error", err?.message || "Could not record audio.");
    }
  };

  const closeRecorderModal = async () => {
    if (recording) {
      try {
        await recorder.stop();
        await setAudioModeAsync({
          allowsRecording: false,
          playsInSilentMode: true,
        });
      } catch {
        // Ignore stop error on dismiss
      }
      setRecording(false);
    }
    setShowRecorderModal(false);
  };

  const playAudioUrl = async (url: string) => {
    try {
      await setAudioModeAsync({
        allowsRecording: false,
        playsInSilentMode: true,
      });
      player.replace({ uri: url });
      player.play();
    } catch (err: any) {
      Alert.alert("Playback Error", err?.message || "Could not play audio.");
    }
  };

  const pickMedia = async () => {
    const res = await ImagePicker.launchImageLibraryAsync({
      mediaTypes: ["images", "videos"],
      quality: 0.85,
    });
    if (!res.canceled && res.assets.length > 0) {
      const asset = res.assets[0];
      const isVideo = asset.type === "video";
      const fallbackName = isVideo ? "field-video.mp4" : "field-photo.jpg";
      const fallbackMime = isVideo ? "video/mp4" : "image/jpeg";
      setPickedMedia({
        uri: asset.uri,
        isVideo,
        fileName: asset.fileName || fallbackName,
        mimeType: asset.mimeType || fallbackMime,
      });
    }
  };

  const handleCreateFieldTag = async () => {
    if (!token || !newTitle.trim() || !newStory.trim()) {
      Alert.alert("Missing Fields", "Please enter a title and story.");
      return;
    }
    if (savingTag) return;

    setSavingTag(true);
    try {
      let audioUriToUpload = recordedAudioUri;
      if (recording) {
        await recorder.stop();
        audioUriToUpload = recorder.uri ?? null;
        setRecordedAudioUri(audioUriToUpload);
        setRecording(false);
        await setAudioModeAsync({
          allowsRecording: false,
          playsInSilentMode: true,
        });
      }

      const res = await authorizedFetch("/tags/", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: newTitle.trim(),
          teaser_hint: newHint.trim(),
          latitude: tagCoords.latitude,
          longitude: tagCoords.longitude,
          unlock_radius_meters: Number(newRadius) || 75,
          visibility: "TEASER",
          story_text: newStory.trim(),
        }),
      });
      const createdTag = await res.json().catch(() => ({}));
      if (!res.ok || !createdTag.id) {
        throw new Error(
          createdTag.error ||
            createdTag.detail ||
            `Could not save tag (HTTP ${res.status}).`
        );
      }

      const uploadWarnings: string[] = [];

      // Upload attached photo or video if selected
      if (pickedMedia) {
        const form = new FormData();
        form.append("file", {
          uri: pickedMedia.uri,
          name: pickedMedia.fileName,
          type: pickedMedia.mimeType,
        } as any);
        form.append("media_type", pickedMedia.isVideo ? "VIDEO" : "IMAGE");
        form.append("caption", "Captured on location");
        const upRes = await authorizedFetch(
          `/tags/${createdTag.id}/upload_media/`,
          { method: "POST", body: form }
        );
        if (!upRes.ok) {
          const errData = await upRes.json().catch(() => ({}));
          uploadWarnings.push(
            errData.error ||
              errData.detail ||
              `Attachment upload failed (HTTP ${upRes.status}).`
          );
        }
      }

      // Upload attached voice story if recorded
      if (audioUriToUpload) {
        const form = new FormData();
        form.append("file", {
          uri: audioUriToUpload,
          name: "field-voice.m4a",
          type: "audio/m4a",
        } as any);
        form.append("media_type", "AUDIO");
        form.append("caption", "Voice story recorded on location");
        const upRes = await authorizedFetch(
          `/tags/${createdTag.id}/upload_media/`,
          { method: "POST", body: form }
        );
        if (!upRes.ok) {
          const errData = await upRes.json().catch(() => ({}));
          uploadWarnings.push(
            errData.error ||
              errData.detail ||
              `Voice upload failed (HTTP ${upRes.status}).`
          );
        }
      }

      setShowRecorderModal(false);
      setNewTitle("");
      setNewHint("");
      setNewStory("");
      setPickedMedia(null);
      setRecordedAudioUri(null);
      setDroppedPin(null);
      fetchNearbyTags(userCoords.latitude, userCoords.longitude);

      if (uploadWarnings.length > 0) {
        Alert.alert(
          "Tag Saved (Media Warning)",
          `The tag was created, but an attachment could not be uploaded:\n${uploadWarnings.join("\n")}`
        );
      }
    } catch (err: any) {
      Alert.alert("Error Creating Tag", err?.message || "Failed to create tag.");
    } finally {
      setSavingTag(false);
    }
  };

  if (!token) {
    return (
      <SafeAreaView style={styles.authContainer}>
        <Text style={styles.logo}>🧭 LOCUS</Text>
        <Text style={styles.subtitle}>
          Stand where your loved ones stood & unlock their stories, photos, and voice.
        </Text>

        <TextInput
          style={styles.input}
          placeholder="Username"
          placeholderTextColor="#64748b"
          value={username}
          onChangeText={setUsername}
          autoCapitalize="none"
        />
        <TextInput
          style={styles.input}
          placeholder="Password"
          placeholderTextColor="#64748b"
          secureTextEntry
          value={password}
          onChangeText={setPassword}
        />

        <TouchableOpacity
          style={styles.primaryBtn}
          onPress={() => signIn(username, password)}
          disabled={loading}
        >
          {loading ? (
            <ActivityIndicator color="#fff" />
          ) : (
            <Text style={styles.primaryBtnText}>Sign In</Text>
          )}
        </TouchableOpacity>

        {__DEV__ && (
          <View style={styles.quickRoleRow}>
            <TouchableOpacity
              style={styles.secondaryBtn}
              onPress={() => signIn("daughter", "locus123")}
            >
              <Text style={styles.secondaryBtnText}>🚶‍♀️ Daughter (Viewer)</Text>
            </TouchableOpacity>
            <TouchableOpacity
              style={styles.secondaryBtn}
              onPress={() => signIn("dad", "locus123")}
            >
              <Text style={styles.secondaryBtnText}>👨‍👧 Dad (Recorder)</Text>
            </TouchableOpacity>
          </View>
        )}
      </SafeAreaView>
    );
  }

  return (
    <SafeAreaView style={styles.container}>
      {/* Header Bar */}
      <View style={styles.header}>
        <View>
          <Text style={styles.headerTitle}>🧭 Locus Scavenger Map</Text>
          <Text style={styles.headerSub}>
            Signed in as {currentUser?.display_name}
          </Text>
        </View>
        <View style={{ flexDirection: "row", gap: 8 }}>
          <TouchableOpacity
            style={styles.logoutBtn}
            onPress={handleRefresh}
            disabled={refreshing}
            accessibilityLabel="Refresh nearby memories"
          >
            {refreshing ? (
              <ActivityIndicator size="small" color="#38bdf8" />
            ) : (
              <Text style={styles.logoutBtnText}>↻</Text>
            )}
          </TouchableOpacity>
          <TouchableOpacity
            style={styles.recordBtn}
            onPress={openRecorder}
          >
            <Text style={styles.recordBtnText}>+ Tag</Text>
          </TouchableOpacity>
          <TouchableOpacity
            style={styles.logoutBtn}
            onPress={handleSignOut}
          >
            <Text style={styles.logoutBtnText}>Exit</Text>
          </TouchableOpacity>
        </View>
      </View>

      {/* Native iOS / Android Google Map */}
      <View style={styles.mapWrapper}>
        <MapView
          ref={mapRef}
          style={styles.map}
          initialRegion={{
            latitude: userCoords.latitude,
            longitude: userCoords.longitude,
            latitudeDelta: 0.025,
            longitudeDelta: 0.025,
          }}
          showsUserLocation
          onPress={(e) => {
            // Taps on existing markers also bubble up here on some platforms; ignore them.
            if ((e.nativeEvent as any).action === "marker-press") return;
            setDroppedPin(e.nativeEvent.coordinate);
          }}
        >
          {/* Dropped pin from the most recent map tap (replaced on each new tap) */}
          {droppedPin && (
            <Marker
              coordinate={droppedPin}
              title="Tag This Spot"
              description={`${droppedPin.latitude.toFixed(5)}, ${droppedPin.longitude.toFixed(5)}`}
              pinColor="#ef4444"
            />
          )}

          {/* Current User / Simulated Walker Pin */}
          <Marker
            coordinate={userCoords}
            title="Your Current Position"
            pinColor="#38bdf8"
          />

          {tags.map((tag) => (
            <React.Fragment key={tag.id}>
              <Marker
                coordinate={{ latitude: tag.latitude, longitude: tag.longitude }}
                title={`${tag.is_unlocked ? "🔓" : "🔒"} ${tag.title}`}
                description={tag.teaser_hint}
                pinColor={
                  tag.is_creator ? "#0284c7" : tag.is_unlocked ? "#10b981" : "#f59e0b"
                }
                onPress={() => setSelectedTag(tag)}
              />
              <MapCircle
                center={{ latitude: tag.latitude, longitude: tag.longitude }}
                radius={tag.unlock_radius_meters}
                strokeColor={tag.is_unlocked ? "#10b981" : "#f59e0b"}
                fillColor={
                  tag.is_unlocked
                    ? "rgba(16, 185, 129, 0.18)"
                    : "rgba(245, 158, 11, 0.18)"
                }
              />
            </React.Fragment>
          ))}
        </MapView>
      </View>

      {/* Bottom Sheet: Selected Memory or Tag Scavenger List */}
      <View style={styles.bottomSheet}>
        {selectedTag ? (
          <ScrollView>
            <View style={styles.tagHeaderRow}>
              <Text style={styles.tagTitle}>
                {selectedTag.is_unlocked ? "🔓" : "🔒"} {selectedTag.title}
              </Text>
              <TouchableOpacity onPress={() => setSelectedTag(null)}>
                <Text style={{ color: "#38bdf8", fontWeight: "700" }}>Close</Text>
              </TouchableOpacity>
            </View>

            <Text style={styles.distanceText}>
              📍 {selectedTag.distance_meters ?? "—"}m away • Unlock Radius:{" "}
              {selectedTag.unlock_radius_meters}m
            </Text>

            {selectedTag.teaser_hint ? (
              <Text style={styles.hintBox}>🧭 Clue: {selectedTag.teaser_hint}</Text>
            ) : null}

            {selectedTag.is_unlocked ? (
              <View style={{ marginTop: 10 }}>
                <Text style={styles.storyBox}>{selectedTag.story_text}</Text>
                {selectedTag.media_items.map((m) => (
                  <View key={m.id} style={{ marginTop: 10 }}>
                    {m.media_type === "IMAGE" && (
                      <Image
                        source={{ uri: m.file_url }}
                        style={{ width: "100%", height: 190, borderRadius: 8 }}
                      />
                    )}
                    {m.media_type === "AUDIO" && (
                      <TouchableOpacity
                        style={styles.audioBtn}
                        onPress={() => playAudioUrl(m.file_url)}
                      >
                        <Text style={styles.primaryBtnText}>
                          🔊 Play Voice Story ({m.caption || "Audio"})
                        </Text>
                      </TouchableOpacity>
                    )}
                    {m.media_type === "VIDEO" && (
                      <TouchableOpacity
                        style={styles.primaryBtn}
                        onPress={() =>
                          Linking.openURL(m.file_url).catch(() =>
                            Alert.alert("Playback Error", "Unable to open video URL.")
                          )
                        }
                      >
                        <Text style={styles.primaryBtnText}>
                          🎬 Watch Video ({m.caption || "Video"})
                        </Text>
                      </TouchableOpacity>
                    )}
                  </View>
                ))}
              </View>
            ) : (
              <View style={styles.lockedPanel}>
                <Text style={styles.lockedText}>
                  Walk within {selectedTag.unlock_radius_meters}m of this pin to unlock{" "}
                  {selectedTag.creator.display_name}'s memory!
                </Text>

                <View style={{ flexDirection: "row", gap: 8, marginTop: 10 }}>
                  <TouchableOpacity
                    style={styles.primaryBtn}
                    onPress={() => handleUnlockTag(selectedTag)}
                  >
                    <Text style={styles.primaryBtnText}>🔓 Unlock Here</Text>
                  </TouchableOpacity>

                  {__DEV__ && (
                    <TouchableOpacity
                      style={styles.secondaryBtn}
                      onPress={() => {
                        // Dev helper to walk directly to the tag's coordinates in emulator
                        simulatingLocationRef.current = true;
                        setUserCoords({
                          latitude: selectedTag.latitude,
                          longitude: selectedTag.longitude,
                        });
                      }}
                    >
                      <Text style={styles.secondaryBtnText}>🚶 Walk to Pin (Sim)</Text>
                    </TouchableOpacity>
                  )}
                </View>
              </View>
            )}
          </ScrollView>
        ) : (
          <FlatList
            data={tags}
            keyExtractor={(item) => item.id}
            refreshing={refreshing}
            onRefresh={handleRefresh}
            renderItem={({ item }) => (
              <TouchableOpacity
                style={styles.listRow}
                onPress={() => setSelectedTag(item)}
              >
                <Text style={styles.listRowTitle}>
                  {item.is_unlocked ? "🔓" : "🔒"} {item.title}
                </Text>
                <Text style={styles.listRowDist}>
                  {item.distance_meters !== null ? `${item.distance_meters}m` : ""}
                </Text>
              </TouchableOpacity>
            )}
          />
        )}
      </View>

      {/* Field Recorder Modal */}
      <Modal
        visible={showRecorderModal}
        animationType="slide"
        transparent={Platform.OS === "ios"}
        onRequestClose={closeRecorderModal}
      >
        <RecorderBackdrop snapshotUri={recorderBgUri}>
          <View style={styles.modalScrim}>
            <KeyboardAvoidingView
              style={styles.modalCenter}
              behavior={Platform.OS === "ios" ? "padding" : undefined}
            >
              <SafeAreaView style={styles.modalCard}>
                <Text style={styles.tagTitle}>
                  📍 Record New Tag at {droppedPin ? "Pinned Location" : "Current Location"}
                </Text>
                <Text style={styles.distanceText}>
                  GPS: {tagCoords.latitude.toFixed(5)}, {tagCoords.longitude.toFixed(5)}
                </Text>

                <TextInput
                  style={styles.input}
                  placeholder="Tag Title (e.g., Childhood Porch)"
                  placeholderTextColor="#64748b"
                  value={newTitle}
                  onChangeText={setNewTitle}
                />
                <TextInput
                  style={styles.input}
                  placeholder="Teaser Hint for Viewer"
                  placeholderTextColor="#64748b"
                  value={newHint}
                  onChangeText={setNewHint}
                />
                <TextInput
                  style={styles.input}
                  placeholder="Unlock Radius in Meters (default 75)"
                  placeholderTextColor="#64748b"
                  keyboardType="numeric"
                  value={newRadius}
                  onChangeText={setNewRadius}
                />
                <TextInput
                  style={[styles.input, { height: 100, textAlignVertical: "top" }]}
                  placeholder="Write the story of this place..."
                  placeholderTextColor="#64748b"
                  multiline
                  value={newStory}
                  onChangeText={setNewStory}
                />

                <View style={{ flexDirection: "row", gap: 8, marginVertical: 10 }}>
                  <TouchableOpacity
                    style={styles.secondaryBtn}
                    onPress={pickMedia}
                    disabled={savingTag}
                  >
                    <Text style={styles.secondaryBtnText}>
                      {pickedMedia
                        ? pickedMedia.isVideo
                          ? "🎬 Video Attached"
                          : "📷 Photo Attached"
                        : "📷 Attach Photo/Video"}
                    </Text>
                  </TouchableOpacity>

                  <TouchableOpacity
                    style={styles.secondaryBtn}
                    onPress={toggleVoiceRecording}
                    disabled={savingTag}
                  >
                    <Text style={styles.secondaryBtnText}>
                      {recording
                        ? "⏹ Stop Recording"
                        : recordedAudioUri
                        ? "🎙️ Voice Recorded"
                        : "🎙️ Record Voice"}
                    </Text>
                  </TouchableOpacity>
                </View>

                <TouchableOpacity
                  style={[styles.primaryBtn, savingTag && { opacity: 0.65 }]}
                  onPress={handleCreateFieldTag}
                  disabled={savingTag}
                >
                  {savingTag ? (
                    <ActivityIndicator color="#fff" />
                  ) : (
                    <Text style={styles.primaryBtnText}>💾 Save Memory Tag</Text>
                  )}
                </TouchableOpacity>
                <TouchableOpacity
                  style={[styles.secondaryBtn, { flex: 0, marginTop: 10 }]}
                  onPress={closeRecorderModal}
                  disabled={savingTag}
                >
                  <Text style={styles.secondaryBtnText}>Cancel</Text>
                </TouchableOpacity>
              </SafeAreaView>
            </KeyboardAvoidingView>
          </View>
        </RecorderBackdrop>
      </Modal>
    </SafeAreaView>
  );
}

// Background behind the recorder form: the live map blurred on iOS (the modal is
// transparent there), a blurred map snapshot on Android.
function RecorderBackdrop({
  snapshotUri,
  children,
}: {
  snapshotUri: string | null;
  children: React.ReactNode;
}) {
  if (Platform.OS === "ios") {
    return (
      <BlurView intensity={40} tint="dark" style={styles.modalBlur}>
        {children}
      </BlurView>
    );
  }
  return (
    <ImageBackground
      source={snapshotUri ? { uri: snapshotUri } : undefined}
      blurRadius={14}
      style={styles.modalContainer}
    >
      {children}
    </ImageBackground>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#0f172a" },
  authContainer: {
    flex: 1,
    backgroundColor: "#0f172a",
    justifyContent: "center",
    padding: 24,
  },
  modalContainer: {
    flex: 1,
    backgroundColor: "#0f172a",
  },
  modalBlur: {
    flex: 1,
  },
  modalScrim: {
    flex: 1,
    backgroundColor: "rgba(15, 23, 42, 0.45)",
  },
  modalCenter: {
    flex: 1,
    justifyContent: "center",
    padding: 16,
  },
  modalCard: {
    backgroundColor: "rgba(15, 23, 42, 0.92)",
    borderRadius: 16,
    borderWidth: 1,
    borderColor: "#334155",
    padding: 20,
    width: "100%",
    maxWidth: 480,
    alignSelf: "center",
  },
  logo: {
    fontSize: 32,
    fontWeight: "800",
    color: "#38bdf8",
    textAlign: "center",
  },
  subtitle: {
    color: "#94a3b8",
    textAlign: "center",
    marginVertical: 12,
    fontSize: 14,
  },
  input: {
    backgroundColor: "#1e293b",
    color: "#f8fafc",
    padding: 12,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: "#334155",
    marginBottom: 10,
  },
  primaryBtn: {
    backgroundColor: "#0284c7",
    padding: 12,
    borderRadius: 8,
    alignItems: "center",
  },
  primaryBtnText: { color: "#fff", fontWeight: "700" },
  secondaryBtn: {
    backgroundColor: "#334155",
    padding: 12,
    borderRadius: 8,
    alignItems: "center",
    flex: 1,
  },
  secondaryBtnText: { color: "#f8fafc", fontWeight: "600", fontSize: 12 },
  quickRoleRow: {
    flexDirection: "row",
    gap: 10,
    marginTop: 16,
  },
  header: {
    paddingHorizontal: 16,
    paddingVertical: 10,
    backgroundColor: "#1e293b",
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
  },
  headerTitle: { color: "#38bdf8", fontWeight: "800", fontSize: 16 },
  headerSub: { color: "#94a3b8", fontSize: 12 },
  recordBtn: {
    backgroundColor: "#0284c7",
    paddingHorizontal: 12,
    paddingVertical: 7,
    borderRadius: 6,
  },
  recordBtnText: { color: "#fff", fontWeight: "700", fontSize: 12 },
  logoutBtn: {
    backgroundColor: "#334155",
    paddingHorizontal: 10,
    paddingVertical: 7,
    borderRadius: 6,
  },
  logoutBtnText: { color: "#cbd5e1", fontSize: 12 },
  mapWrapper: { flex: 1 },
  map: { width: "100%", height: "100%" },
  bottomSheet: {
    height: 250,
    backgroundColor: "#1e293b",
    borderTopLeftRadius: 16,
    borderTopRightRadius: 16,
    padding: 16,
  },
  tagHeaderRow: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
  },
  tagTitle: { color: "#f8fafc", fontSize: 17, fontWeight: "700" },
  distanceText: { color: "#94a3b8", fontSize: 12, marginTop: 4 },
  hintBox: {
    backgroundColor: "#0f172a",
    color: "#bae6fd",
    padding: 8,
    borderRadius: 6,
    marginTop: 8,
    fontSize: 12,
  },
  storyBox: {
    backgroundColor: "#0f172a",
    color: "#f1f5f9",
    padding: 12,
    borderRadius: 8,
    lineHeight: 20,
  },
  audioBtn: {
    backgroundColor: "#10b981",
    padding: 10,
    borderRadius: 8,
    alignItems: "center",
  },
  lockedPanel: {
    backgroundColor: "rgba(245, 158, 11, 0.12)",
    borderColor: "#f59e0b",
    borderWidth: 1,
    padding: 12,
    borderRadius: 8,
    marginTop: 10,
  },
  lockedText: { color: "#fde68a", fontSize: 13 },
  listRow: {
    flexDirection: "row",
    justifyContent: "space-between",
    paddingVertical: 12,
    borderBottomWidth: 1,
    borderBottomColor: "#334155",
  },
  listRowTitle: { color: "#f8fafc", fontWeight: "600" },
  listRowDist: { color: "#38bdf8", fontWeight: "700" },
});
