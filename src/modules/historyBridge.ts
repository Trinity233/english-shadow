/**
 * 跨组件的快捷键命令桥接：由挂载中的面板注册实现，App 级快捷键统一调用。
 * 避免 store 与 React 组件之间循环依赖。
 */
export const commandBridge = {
  saveSubtitlesNow: null as (() => Promise<boolean>) | null,
  undoSubtitle: null as (() => boolean) | null,
  redoSubtitle: null as (() => boolean) | null,
  canUndoSubtitle: null as (() => boolean) | null,
  canRedoSubtitle: null as (() => boolean) | null,

  undoClip: null as (() => Promise<boolean>) | null,
  redoClip: null as (() => Promise<boolean>) | null,
  canUndoClip: null as (() => boolean) | null,
  canRedoClip: null as (() => boolean) | null,

  /** 统一时间线撤销/重做（由 unifiedHistory 模块初始化注册） */
  unifiedUndo: null as (() => Promise<boolean>) | null,
  unifiedRedo: null as (() => Promise<boolean>) | null,
  /** 切换项目时清空内存撤销栈、片段 C 起点状态与协调器 token */
  resetProjectHistory: null as (() => void) | null,
};
