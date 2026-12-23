export const DEFAULT_AVATAR_ID = "orbit";

export const AVATARS = [
  {
    id: "orbit",
    name: "Orbit",
    animated: true,
    static: require("../../assets/avatars/static/orbit.png"),
    focus: require("../../assets/avatars/focus/orbit.webp"),
    shy: require("../../assets/avatars/shy/orbit.webp"),
  },
  {
    id: "boba",
    name: "Boba",
    animated: true,
    static: require("../../assets/avatars/static/boba.png"),
    focus: require("../../assets/avatars/focus/boba.webp"),
    shy: require("../../assets/avatars/shy/boba.webp"),
  },
  {
    id: "kaju",
    name: "Kaju",
    animated: true,
    static: require("../../assets/avatars/static/kaju.png"),
    focus: require("../../assets/avatars/focus/kaju.webp"),
    shy: require("../../assets/avatars/shy/kaju.webp"),
  },
  {
    id: "maple",
    name: "Maple",
    animated: true,
    static: require("../../assets/avatars/static/maple.png"),
    focus: require("../../assets/avatars/focus/maple.webp"),
    shy: require("../../assets/avatars/shy/maple.webp"),
  },
  {
    id: "mirchi",
    name: "Mirchi",
    animated: true,
    static: require("../../assets/avatars/static/mirchi.png"),
    focus: require("../../assets/avatars/focus/mirchi.webp"),
    shy: require("../../assets/avatars/shy/mirchi.webp"),
  },
  {
    id: "momo",
    name: "Momo",
    animated: true,
    static: require("../../assets/avatars/static/momo.png"),
    focus: require("../../assets/avatars/focus/momo.webp"),
    shy: require("../../assets/avatars/shy/momo.webp"),
  },
  {
    id: "piku",
    name: "Piku",
    animated: true,
    static: require("../../assets/avatars/static/piku.png"),
    focus: require("../../assets/avatars/focus/piku.webp"),
    shy: require("../../assets/avatars/shy/piku.webp"),
  },
  {
    id: "pip",
    name: "Pip",
    animated: true,
    static: require("../../assets/avatars/static/pip.png"),
    focus: require("../../assets/avatars/focus/pip.webp"),
    shy: require("../../assets/avatars/shy/pip.webp"),
  },
  {
    id: "arjun",
    name: "Arjun",
    animated: false,
    static: require("../../assets/avatars/static/arjun.png"),
  },
  {
    id: "iya",
    name: "Iya",
    animated: false,
    static: require("../../assets/avatars/static/iya.png"),
  },
  {
    id: "kabir",
    name: "Kabir",
    animated: false,
    static: require("../../assets/avatars/static/kabir.png"),
  },
  {
    id: "meera",
    name: "Meera",
    animated: false,
    static: require("../../assets/avatars/static/meera.png"),
  },
  {
    id: "tara",
    name: "Tara",
    animated: false,
    static: require("../../assets/avatars/static/tara.png"),
  },
  {
    id: "veer",
    name: "Veer",
    animated: false,
    static: require("../../assets/avatars/static/veer.png"),
  },
  {
    id: "cooper",
    name: "Classic",
    animated: false,
    static: require("../../assets/cooper_mascot.jpg"),
  },
];

const AVATAR_MAP = Object.fromEntries(AVATARS.map((item) => [item.id, item]));

export function getAvatarEntry(avatarId) {
  return AVATAR_MAP[avatarId] || AVATAR_MAP[DEFAULT_AVATAR_ID];
}

export function getAvatarSource(avatarId, mode = "static") {
  const entry = getAvatarEntry(avatarId);
  return entry[mode] || entry.static;
}
