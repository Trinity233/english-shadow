/**
 * 跨编辑域统一时间线撤销/重做协调器（任务书第五部分：片段编辑纳入统一撤销历史）。
 *
 * 设计：不合并各域内部复杂快照数据，而是用「全局有序域令牌栈」记录每次真实编辑提交的先后顺序；
 * Ctrl+Z 永远先撤全局时间上最后发生的那次编辑（不管它属于字幕还是片段/音轨），Ctrl+Y 按严格逆序重做。
 * 当用户直接点击字幕面板自己的撤销按钮时，通过 subtitleHistory 的事件监听器同步 token 栈，保持两侧一致。
 */

import { commandBridge } from './historyBridge';
import { setSubtitleHistoryListener, type SubtitleHistoryEvent } from './subtitleHistory';

export type EditDomain = 'clip' | 'subtitle' | 'subtitleTrack';

export interface DomainUndoExecutor {
  undo: () => Promise<boolean> | boolean;
  redo: () => Promise<boolean> | boolean;
  canUndo: () => boolean;
  canRedo: () => boolean;
  /** 切项目清空协调器时同步清理域内部撤销栈（可选）。 */
  reset?: () => void;
}

export class UnifiedUndoCoordinator {
  private undoTokens: EditDomain[] = [];
  private redoTokens: EditDomain[] = [];
  private executors = new Map<EditDomain, DomainUndoExecutor>();
  private suppressNotify = false;
  private inFlight = false;

  registerDomain(domain: EditDomain, executor: DomainUndoExecutor): void {
    this.executors.set(domain, executor);
  }

  /** 一次新编辑提交：入 undoTokens 并清空 redo 分支（标准线性撤销语义）。 */
  notifyCommitted(domain: EditDomain): void {
    this.undoTokens.push(domain);
    this.redoTokens = [];
  }

  /** 外部按钮直接触发某域 undo 成功后的同步（非协调器发起时）。 */
  notifyExternalUndo(domain: EditDomain): void {
    if (this.suppressNotify) return;
    this.removeLastOccurrence(this.undoTokens, domain);
    this.redoTokens.push(domain);
  }

  notifyExternalRedo(domain: EditDomain): void {
    if (this.suppressNotify) return;
    this.removeLastOccurrence(this.redoTokens, domain);
    this.undoTokens.push(domain);
  }

  notifyExternalReset(domain: EditDomain): void {
    this.undoTokens = this.undoTokens.filter((d) => d !== domain);
    this.redoTokens = this.redoTokens.filter((d) => d !== domain);
  }

  /** 新编辑发起后端失败回滚时，收回刚压入但并未真正生效的域 token（不动 redo 栈）。 */
  notifyRollback(domain: EditDomain): void {
    this.removeLastOccurrence(this.undoTokens, domain);
  }

  private removeLastOccurrence(tokens: EditDomain[], target: EditDomain): void {
    const idx = tokens.lastIndexOf(target);
    if (idx >= 0) tokens.splice(idx, 1);
  }

  /**
   * 严格栈顶优先撤销：
   * - 只处理全局最后提交的那个域，绝不因某一域撤销失败而越权去撤销更早的另一个域（防跨域误回滚）；
   * - 栈顶 token 对应的域已无内容可撤（陈旧 token）时，仅清理该陈旧 token 后重试；
   * - 并发按 Ctrl+Z 时串行丢弃重入，避免两份快照交叉应用。
   */
  async undo(): Promise<boolean> {
    if (this.inFlight) return false;
    this.inFlight = true;
    try {
      while (this.undoTokens.length > 0) {
        const top = this.undoTokens[this.undoTokens.length - 1];
        const exec = this.executors.get(top);
        if (!exec || !exec.canUndo()) {
          this.removeLastOccurrence(this.undoTokens, top);
          continue;
        }
        this.suppressNotify = true;
        let ok = false;
        try {
          ok = Boolean(await exec.undo());
        } finally {
          this.suppressNotify = false;
        }
        if (!ok) return false;
        this.removeLastOccurrence(this.undoTokens, top);
        this.redoTokens.push(top);
        return true;
      }
      return false;
    } finally {
      this.inFlight = false;
    }
  }

  async redo(): Promise<boolean> {
    if (this.inFlight) return false;
    this.inFlight = true;
    try {
      while (this.redoTokens.length > 0) {
        const top = this.redoTokens[this.redoTokens.length - 1];
        const exec = this.executors.get(top);
        if (!exec || !exec.canRedo()) {
          this.removeLastOccurrence(this.redoTokens, top);
          continue;
        }
        this.suppressNotify = true;
        let ok = false;
        try {
          ok = Boolean(await exec.redo());
        } finally {
          this.suppressNotify = false;
        }
        if (!ok) return false;
        this.removeLastOccurrence(this.redoTokens, top);
        this.undoTokens.push(top);
        return true;
      }
      return false;
    } finally {
      this.inFlight = false;
    }
  }

  reset(): void {
    this.undoTokens = [];
    this.redoTokens = [];
    for (const exec of this.executors.values()) {
      exec.reset?.();
    }
  }

  /** 仅供单元测试审计内部 token 栈一致性 */
  debugTokens(): { undo: EditDomain[]; redo: EditDomain[] } {
    return { undo: [...this.undoTokens], redo: [...this.redoTokens] };
  }
}

export const unifiedUndoCoordinator = new UnifiedUndoCoordinator();

let installed = false;

/** 安装字幕历史事件钩子与命令桥（模块只执行一次，clipStore 导入本模块即自动加载）。 */
export function installUnifiedHistory(): void {
  if (installed) return;
  installed = true;

  unifiedUndoCoordinator.registerDomain('clip', {
    undo: () => (commandBridge.undoClip ? commandBridge.undoClip() : false),
    redo: () => (commandBridge.redoClip ? commandBridge.redoClip() : false),
    canUndo: () => (commandBridge.canUndoClip ? commandBridge.canUndoClip() : false),
    canRedo: () => (commandBridge.canRedoClip ? commandBridge.canRedoClip() : false),
  });
  unifiedUndoCoordinator.registerDomain('subtitle', {
    undo: () => (commandBridge.undoSubtitle ? commandBridge.undoSubtitle() : false),
    redo: () => (commandBridge.redoSubtitle ? commandBridge.redoSubtitle() : false),
    canUndo: () => (commandBridge.canUndoSubtitle ? commandBridge.canUndoSubtitle() : false),
    canRedo: () => (commandBridge.canRedoSubtitle ? commandBridge.canRedoSubtitle() : false),
  });

  setSubtitleHistoryListener((ev: SubtitleHistoryEvent) => {
    if (ev === 'commit' || ev === 'push') unifiedUndoCoordinator.notifyCommitted('subtitle');
    else if (ev === 'undo') unifiedUndoCoordinator.notifyExternalUndo('subtitle');
    else if (ev === 'redo') unifiedUndoCoordinator.notifyExternalRedo('subtitle');
    else if (ev === 'reset') unifiedUndoCoordinator.notifyExternalReset('subtitle');
  });

  commandBridge.unifiedUndo = () => unifiedUndoCoordinator.undo();
  commandBridge.unifiedRedo = () => unifiedUndoCoordinator.redo();
}

installUnifiedHistory();
