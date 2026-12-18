import { describe, expect, it } from 'vitest';
import {
  DEFAULT_COMMANDS,
  LEGACY_BUILTIN_FIELDS,
  REMOVED_BUILTIN_COMMAND_IDS,
  migrateBuiltinDefaults,
  withBuiltinDefaults,
  type EthanCommand,
} from './index';

const make = (id: string, builtin = true): EthanCommand => ({
  id, label: id, icon: '•', scope: 'selection', promptTemplate: '', builtin,
});

describe('内置指令精简', () => {
  it('默认集只剩 问本页/就选中提问，问本页排第一', () => {
    expect(DEFAULT_COMMANDS.map(c => c.id)).toEqual([
      'ask-page', 'ask-selection',
    ]);
  });

  it('升级后清掉已下线的旧内置项', () => {
    const saved = [
      ...DEFAULT_COMMANDS,
      ...REMOVED_BUILTIN_COMMAND_IDS.map(id => make(id)),
    ];
    const out = withBuiltinDefaults(saved);
    expect(out.some(c => (REMOVED_BUILTIN_COMMAND_IDS as readonly string[]).includes(c.id))).toBe(false);
    expect(out).toHaveLength(DEFAULT_COMMANDS.length);
  });

  it('同 id 的用户自定义指令不被当成旧内置项删掉', () => {
    const custom = make('translate', false);
    const out = withBuiltinDefaults([custom]);
    expect(out.find(c => c.id === 'translate')).toBe(custom);
  });

  it('清理过旧项时把问本页挪到第一位，其余用户顺序保留', () => {
    const saved = [make('summary'), make('translate'), make('ask-page'), make('polish')];
    const out = withBuiltinDefaults(saved);
    expect(out.map(c => c.id)).toEqual(['ask-page', 'ask-selection']);
  });

  it('升级时把旧版「问本页」提示词迁移成「先摘要再追问」', () => {
    const oldAskPage = { ...DEFAULT_COMMANDS[0]!, promptTemplate: LEGACY_BUILTIN_FIELDS['ask-page']![0]!.from };
    const out = withBuiltinDefaults([oldAskPage]);
    const ask = out.find(c => c.id === 'ask-page')!;
    expect(ask.promptTemplate).toBe(DEFAULT_COMMANDS[0]!.promptTemplate);
    expect(ask.promptTemplate).toContain('结构化摘要');
  });

  it('用户自己改过的提示词不被迁移覆盖', () => {
    const custom = { ...DEFAULT_COMMANDS[0]!, promptTemplate: '我自己的提示词 {content}' };
    const out = withBuiltinDefaults([custom]);
    expect(out.find(c => c.id === 'ask-page')!.promptTemplate).toBe('我自己的提示词 {content}');
  });

  it('旧版「就选中提问」图标 ❓ 迁移为 🎯', () => {
    const old = { ...DEFAULT_COMMANDS[1]!, icon: '❓' };
    expect(migrateBuiltinDefaults([old])[0]!.icon).toBe('🎯');
  });

  it('没有旧项时不动用户顺序，只补缺失的内置项', () => {
    const saved = [make('polish'), make('summary')];
    const out = withBuiltinDefaults(saved);
    expect(out.map(c => c.id)).toEqual(['ask-page', 'ask-selection']);
  });
});
