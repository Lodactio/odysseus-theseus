// Settings feature entry point. The legacy Settings coordinator
// (static/js/settings.js) composes this with its own load/save functions.

export { mountServerSettingRows } from './ui/serverSettingRows.js';
export {
  SERVER_SETTING_GROUPS,
  allServerSettingFields,
} from './domain/serverSettingRows.js';
