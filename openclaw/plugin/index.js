/** Prometeo OpenClaw plugin entry. */

import { definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";
import { register } from "./lib/plugin.js";

export default definePluginEntry({
  id: "prometeo",
  name: "Prometeo",
  description: "Study coach. The agent routes learner intent to Prometeo tools; Prometeo owns the learning loop and sends its own messages.",
  register(api) {
    register(api);
  },
});
