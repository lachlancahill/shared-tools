/**
 * The chat page's elements, looked up once.
 */

const byId = (id) => document.getElementById(id);

export const el = {
  layout: byId('layout'),
  main: byId('main'),
  messages: byId('messages'),
  turns: byId('turns'),
  jump: byId('jump-button'),
  toast: byId('toast'),
  status: byId('status'),

  // Composer.
  form: byId('composer'),
  input: byId('message-input'),
  send: byId('send-button'),
  stop: byId('stop-button'),
  attachments: byId('attachment-input'),
  attachmentList: byId('attachment-list'),
  codeChip: byId('code-chip'),
  promptChip: byId('prompt-chip'),
  activePrompt: byId('active-prompt'),
  skillChip: byId('skill-chip'),
  skillNames: byId('skill-names'),
  contextMeter: byId('context-meter'),
  contextFill: byId('context-fill'),
  modelName: byId('model-name'),
  modelEffort: byId('model-effort'),

  // Its menus.
  addMenu: byId('add-menu'),
  attachItem: byId('attach-item'),
  codeItem: byId('code-item'),
  codeHint: byId('code-hint'),
  promptItem: byId('prompt-item'),
  promptCurrent: byId('prompt-current'),
  temperatureRow: byId('temperature-row'),
  temperature: byId('temperature-input'),
  temperatureValue: byId('temperature-value'),
  temperatureHint: byId('temperature-hint'),
  modelMenu: byId('model-menu'),
  effortRow: byId('effort-row'),
  effortOptions: byId('effort-options'),
  effortCaption: byId('effort-caption'),
  modelOptions: byId('model-options'),
  promptDialog: byId('prompt-dialog'),
  promptOptions: byId('prompt-options'),
  systemPrompt: byId('system-prompt-input'),

  // Shell.
  sidebarPanel: byId('sidebar'),
  sidebarScroll: byId('sidebar-scroll'),
  sidebar: byId('conversation-list'),
  sentinel: byId('sidebar-sentinel'),
  sidebarSplitter: byId('sidebar-splitter'),
  veil: byId('sidebar-veil'),
  newChat: byId('new-chat-button'),
  newChatTop: byId('new-chat-top'),
  search: byId('search-button'),
  // Absent when projects are not available on this deployment.
  projectsToggle: byId('projects-toggle'),
  projectList: byId('project-list'),
  newProject: byId('new-project-button'),
  // The bar's menu (nav.py), which this page fills from its bootstrap.
  spendDetail: byId('spend-detail'),
  usageTrack: byId('usage-track'),
  usageBar: byId('usage-bar'),
  avatar: byId('avatar'),
  accountName: byId('account-name'),
  projectChip: byId('project-chip'),
  titleButton: byId('title-button'),
  title: byId('chat-title'),
  palette: byId('palette'),
  paletteInput: byId('palette-input'),
  paletteResults: byId('palette-results'),
  filesToggle: byId('files-toggle'),
  panel: byId('panel'),
};
