import { createApp } from "vue";
import { Quasar, Notify } from "quasar";

import "@quasar/extras/material-icons/material-icons.css";
import "quasar/src/css/index.sass";
import "./css/app.scss";

import App from "./App.vue";

createApp(App)
  .use(Quasar, { plugins: { Notify }, config: { dark: true } })
  .mount("#app");
