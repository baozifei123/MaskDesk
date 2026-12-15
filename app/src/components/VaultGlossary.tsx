import React, { useEffect, useMemo, useState } from "react";
import {
  Download,
  FileSpreadsheet,
  GitMerge,
  KeyRound,
  Plus,
  Search,
  Trash2,
  Upload,
} from "lucide-react";
import { api, isTauriRuntime, pickOpenFile } from "../api/client";
import {
  CATEGORY_META,
  type CustomTerm,
  type EntityCategory,
  type EntityMapping,
} from "../types/maskdesk";

interface VaultGlossaryProps {
  projectId: string;
  projectName: string;
  onWiped: () => void;
  onDataChanged: () => void;
}

export const VaultGlossary: React.FC<VaultGlossaryProps> = ({
  projectId,
  projectName,
  onWiped,
  onDataChanged,
}) => {
  const [entities, setEntities] = useState<EntityMapping[]>([]);
  const [customTerms, setCustomTerms] = useState<CustomTerm[]>([]);
  const [whitelist, setWhitelist] = useState<string[]>([]);
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Add custom term form
  const [newTerm, setNewTerm] = useState("");
  const [newAliases, setNewAliases] = useState("");
  const [newCategory, setNewCategory] = useState<EntityCategory>("COMPANY");

  // Add whitelist form
  const [newWhitelist, setNewWhitelist] = useState("");

  // Merge entity selection & search
  const [mergePrimary, setMergePrimary] = useState<string | null>(null);
  const [entityQuery, setEntityQuery] = useState("");

  const filteredEntities = useMemo(() => {
    const q = entityQuery.trim().toLowerCase();
    if (!q) return entities;
    return entities.filter(
      (e) =>
        e.canonical_text.toLowerCase().includes(q) ||
        e.token.toLowerCase().includes(q) ||
        e.aliases.some((a) => a.toLowerCase().includes(q))
    );
  }, [entities, entityQuery]);

  // Export/Import glossary
  const [bundlePwd, setBundlePwd] = useState("");
  const [bundleText, setBundleText] = useState("");
  const [spreadsheetPath, setSpreadsheetPath] = useState("");

  const handleImportSpreadsheet = async (target: "custom_terms" | "whitelist") => {
    setError(null);
    let targetPath = spreadsheetPath.trim().replace(/^["']|["']$/g, "");
    if (!targetPath && isTauriRuntime()) {
      const picked = await pickOpenFile([
        { name: "Excel / CSV 词库表", extensions: ["xlsx", "csv"] },
      ]);
      if (!picked) return;
      targetPath = picked;
      setSpreadsheetPath(picked);
    }
    if (!targetPath) {
      setError("请先选择或填写 .xlsx / .csv 词库表格路径");
      return;
    }
    try {
      const res = await api.importGlossarySpreadsheet(projectId, targetPath, target);
      setStatus(
        `已从表格批量导入 ${res.imported_count} 条${target === "whitelist" ? "白名单" : "自定义敏感词"}。`
      );
      await loadAll();
      onDataChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const loadAll = async () => {
    try {
      const [ents, gloss] = await Promise.all([
        api.listEntities(projectId),
        api.getGlossary(projectId),
      ]);
      setEntities(ents);
      setCustomTerms(gloss.custom_terms);
      setWhitelist(gloss.whitelist);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  useEffect(() => {
    void loadAll();
  }, [projectId]);

  const handleAddTerm = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newTerm.trim()) return;
    setError(null);
    try {
      const aliases = newAliases
        .split(/[,，\s]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      await api.addCustomTerm(projectId, newTerm.trim(), newCategory, aliases);
      setNewTerm("");
      setNewAliases("");
      await loadAll();
      onDataChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleAddWhitelist = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newWhitelist.trim()) return;
    await api.addWhitelist(projectId, newWhitelist.trim());
    setNewWhitelist("");
    await loadAll();
    onDataChanged();
  };

  const handleMerge = async (secondaryId: string) => {
    if (!mergePrimary || mergePrimary === secondaryId) return;
    try {
      await api.mergeEntities(projectId, mergePrimary, secondaryId);
      setMergePrimary(null);
      setStatus("实体已合并，后续脱敏与还原将共享同一代号。");
      await loadAll();
      onDataChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleExport = async () => {
    if (!bundlePwd.trim()) {
      setError("请先输入加密口令再导出词库");
      return;
    }
    setError(null);
    const res = await api.exportGlossary(projectId, bundlePwd);
    setBundleText(res.bundle_json);
    setStatus("已生成 AES-256-GCM 加密词库文本，可复制保存或发送给团队成员。");
  };

  const handleImport = async () => {
    if (!bundlePwd.trim() || !bundleText.trim()) {
      setError("请输入解密口令并粘贴加密词库 JSON");
      return;
    }
    setError(null);
    try {
      const res = await api.importGlossary(projectId, bundleText, bundlePwd);
      setStatus(`导入成功：${res.custom_terms} 个自定义敏感词，${res.whitelist_terms} 个白名单。`);
      await loadAll();
      onDataChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleWipe = async () => {
    const ok = window.confirm(
      `确认彻底销毁项目“${projectName}”？\n此操作将清除该项目所有加密映射表与词库并执行 SQLite VACUUM，无法撤销。`
    );
    if (!ok) return;
    await api.wipeProject(projectId);
    onWiped();
  };

  return (
    <div className="flex h-full flex-col gap-4 overflow-y-auto p-5">
      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-2 text-xs text-rose-800">
          {error}
        </div>
      )}
      {status && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3.5 py-2 text-xs text-emerald-800">
          {status}
        </div>
      )}

      {/* Entity Mapping Table */}
      <section className="rounded-xl border border-stone-200 bg-white p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-stone-800">
              项目实体映射总表（共 {entities.length} 条 · 本地 AES-256-GCM 加密存储）
            </h3>
            <p className="text-xs text-stone-500">
              同一项目下所有 Word / Excel / 文本共享此映射表；点击“设为合并主实体”可将另一实体归并为简称。
            </p>
          </div>
          <div className="flex items-center gap-2">
            {entities.length > 0 && (
              <div className="relative">
                <Search className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-stone-400" />
                <input
                  type="text"
                  value={entityQuery}
                  onChange={(e) => setEntityQuery(e.target.value)}
                  placeholder="搜索原词 / 简称 / 代号…"
                  className="w-52 rounded-lg border border-stone-300 bg-white py-1 pr-2.5 pl-7 text-xs outline-none focus:border-teal-600"
                />
              </div>
            )}
            {mergePrimary && (
              <button
                type="button"
                onClick={() => setMergePrimary(null)}
                className="rounded-md bg-amber-50 px-2.5 py-1 text-xs font-medium text-amber-800 ring-1 ring-amber-200"
              >
                取消合并模式
              </button>
            )}
          </div>
        </div>

        {entities.length === 0 ? (
          <div className="rounded-lg border border-dashed border-stone-200 py-8 text-center text-xs text-stone-400">
            该项目尚未执行过脱敏，完成首次脱敏后这里会自动沉淀实体映射。
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-stone-200 text-stone-500">
                  <th className="py-2 pr-3 font-medium">可逆代号</th>
                  <th className="py-2 pr-3 font-medium">类别</th>
                  <th className="py-2 pr-3 font-medium">主实体全称</th>
                  <th className="py-2 pr-3 font-medium">关联简称/别名</th>
                  <th className="py-2 pr-3 font-medium">不可逆掩码</th>
                  <th className="py-2 text-right font-medium">归并操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-100">
                {filteredEntities.map((e) => {
                  const meta = CATEGORY_META[e.category] ?? CATEGORY_META.CUSTOM;
                  const isPrimary = mergePrimary === e.id;
                  return (
                    <tr key={e.id} className={isPrimary ? "bg-teal-50/60" : "hover:bg-stone-50"}>
                      <td className="py-2.5 pr-3 font-mono font-semibold text-teal-800">
                        {e.token}
                      </td>
                      <td className="py-2.5 pr-3">
                        <span className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${meta.bg} ${meta.text}`}>
                          {meta.label}
                        </span>
                      </td>
                      <td className="py-2.5 pr-3 font-medium text-stone-900">{e.canonical_text}</td>
                      <td className="py-2.5 pr-3 text-stone-600">
                        {e.aliases.length > 0 ? e.aliases.join("、") : "—"}
                      </td>
                      <td className="py-2.5 pr-3 font-mono text-stone-500">{e.irreversible_mask}</td>
                      <td className="py-2.5 text-right">
                        <div className="inline-flex items-center justify-end gap-1">
                          {!mergePrimary ? (
                            <>
                              <button
                                type="button"
                                onClick={() => setMergePrimary(e.id)}
                                className="inline-flex items-center gap-1 rounded px-2 py-1 text-[11px] text-stone-600 hover:bg-stone-200/70"
                              >
                                <GitMerge className="h-3 w-3" />
                                设为主实体
                              </button>
                              <button
                                type="button"
                                title="删除该历史映射记录（不再自动带出）"
                                onClick={async () => {
                                  try {
                                    await api.deleteEntity(projectId, e.id);
                                    setStatus(`已删除历史实体“${e.canonical_text}”`);
                                    await loadAll();
                                    onDataChanged();
                                  } catch (err) {
                                    setError(err instanceof Error ? err.message : String(err));
                                  }
                                }}
                                className="rounded p-1 text-stone-400 hover:bg-rose-50 hover:text-rose-600"
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                              </button>
                            </>
                          ) : isPrimary ? (
                            <span className="text-[11px] font-semibold text-teal-700">当前主实体</span>
                          ) : (
                            <button
                              type="button"
                              onClick={() => handleMerge(e.id)}
                              className="rounded bg-teal-700 px-2 py-1 text-[11px] font-medium text-white hover:bg-teal-800"
                            >
                              并入主实体
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Custom Dictionary & Whitelist */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <section className="rounded-xl border border-stone-200 bg-white p-4">
          <h3 className="text-sm font-semibold text-stone-800">项目自定义敏感词库</h3>
          <p className="mt-0.5 text-xs text-stone-500">
            如项目代号（北极星）、内部产品名、特定客户简称，扫描时 100% 强制命中。
          </p>
          <form onSubmit={handleAddTerm} className="mt-3 flex flex-wrap gap-2 text-xs">
            <input
              type="text"
              value={newTerm}
              onChange={(e) => setNewTerm(e.target.value)}
              placeholder="敏感词全称"
              className="flex-1 rounded-lg border border-stone-200 px-2.5 py-1.5 outline-none focus:border-teal-600"
            />
            <input
              type="text"
              value={newAliases}
              onChange={(e) => setNewAliases(e.target.value)}
              placeholder="简称（逗号分隔，可选）"
              className="w-40 rounded-lg border border-stone-200 px-2.5 py-1.5 outline-none focus:border-teal-600"
            />
            <select
              value={newCategory}
              onChange={(e) => setNewCategory(e.target.value as EntityCategory)}
              className="rounded-lg border border-stone-200 bg-white px-2 py-1.5 outline-none"
            >
              <option value="COMPANY">公司</option>
              <option value="PERSON">人物</option>
              <option value="CUSTOM">自定义</option>
              <option value="LOCATION">地址</option>
            </select>
            <button
              type="submit"
              className="inline-flex items-center gap-1 rounded-lg bg-stone-900 px-3 py-1.5 font-medium text-white hover:bg-stone-800"
            >
              <Plus className="h-3.5 w-3.5" />
              添加
            </button>
          </form>

          <div className="mt-3 flex flex-wrap gap-1.5">
            {customTerms.map((t) => (
              <span
                key={t.text}
                className="inline-flex items-center gap-1.5 rounded-full bg-teal-50 px-2.5 py-1 text-xs text-teal-900 ring-1 ring-teal-200"
              >
                <span className="font-medium">{t.text}</span>
                {t.aliases.length > 0 && (
                  <span className="text-[10px] text-teal-700">({t.aliases.join("/")})</span>
                )}
                <button
                  type="button"
                  onClick={async () => {
                    await api.removeCustomTerm(projectId, t.text);
                    await loadAll();
                    onDataChanged();
                  }}
                  className="text-teal-500 hover:text-rose-600"
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        </section>

        <section className="rounded-xl border border-stone-200 bg-white p-4">
          <h3 className="text-sm font-semibold text-stone-800">项目白名单（永不误报）</h3>
          <p className="mt-0.5 text-xs text-stone-500">
            系统已内置中国证监会、财政部、三大交易所等公共机构白名单，此处可补充项目专属放行词。
          </p>
          <form onSubmit={handleAddWhitelist} className="mt-3 flex gap-2 text-xs">
            <input
              type="text"
              value={newWhitelist}
              onChange={(e) => setNewWhitelist(e.target.value)}
              placeholder="输入不需要脱敏的公共名词/通用简称"
              className="flex-1 rounded-lg border border-stone-200 px-2.5 py-1.5 outline-none focus:border-teal-600"
            />
            <button
              type="submit"
              className="inline-flex items-center gap-1 rounded-lg bg-stone-900 px-3 py-1.5 font-medium text-white hover:bg-stone-800"
            >
              <Plus className="h-3.5 w-3.5" />
              放行
            </button>
          </form>

          <div className="mt-3 flex flex-wrap gap-1.5">
            {whitelist.map((w) => (
              <span
                key={w}
                className="inline-flex items-center gap-1.5 rounded-full bg-stone-100 px-2.5 py-1 text-xs text-stone-700"
              >
                {w}
                <button
                  type="button"
                  onClick={async () => {
                    await api.removeWhitelist(projectId, w);
                    await loadAll();
                    onDataChanged();
                  }}
                  className="text-stone-400 hover:text-rose-600"
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        </section>
      </div>

      {/* Excel / CSV Bulk Glossary Import */}
      <section className="rounded-xl border border-stone-200 bg-white p-4">
        <div className="flex items-center gap-2">
          <FileSpreadsheet className="h-4 w-4 text-teal-700" />
          <h3 className="text-sm font-semibold text-stone-800">
            从 Excel / CSV 一键批量导入词库或白名单
          </h3>
        </div>
        <p className="mt-0.5 text-xs text-stone-500">
          直接导入现成的《关联方清单.xlsx》《客户名单.csv》（列格式支持：敏感词 | 简称 | 类型），省去逐条录入。
        </p>
        <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
          <input
            type="text"
            value={spreadsheetPath}
            onChange={(e) => setSpreadsheetPath(e.target.value)}
            placeholder="选择或输入 .xlsx / .csv 表格路径"
            className="min-w-[240px] flex-1 rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1.5 outline-none focus:border-teal-600 focus:bg-white"
          />
          <button
            type="button"
            onClick={() => handleImportSpreadsheet("custom_terms")}
            className="inline-flex items-center gap-1 rounded-lg bg-teal-700 px-3 py-1.5 font-medium text-white hover:bg-teal-800"
          >
            <Upload className="h-3.5 w-3.5" />
            导入为敏感词库
          </button>
          <button
            type="button"
            onClick={() => handleImportSpreadsheet("whitelist")}
            className="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-3 py-1.5 font-medium text-stone-700 hover:bg-stone-50"
          >
            <Upload className="h-3.5 w-3.5" />
            导入为白名单
          </button>
        </div>
      </section>

      {/* Encrypted Glossary Export/Import + Danger Wipe */}
      <section className="rounded-xl border border-stone-200 bg-white p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <KeyRound className="h-4 w-4 text-teal-700" />
            <h3 className="text-sm font-semibold text-stone-800">
              加密词库迁移与项目彻底销毁
            </h3>
          </div>
          <button
            type="button"
            onClick={handleWipe}
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-100"
          >
            <Trash2 className="h-3.5 w-3.5" />
            彻底销毁当前项目（含 VACUUM）
          </button>
        </div>

        <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
          <input
            type="password"
            value={bundlePwd}
            onChange={(e) => setBundlePwd(e.target.value)}
            placeholder="输入导出/导入加密口令"
            className="w-56 rounded-lg border border-stone-200 px-2.5 py-1.5 outline-none focus:border-teal-600"
          />
          <button
            type="button"
            onClick={handleExport}
            className="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-3 py-1.5 font-medium text-stone-700 hover:bg-stone-50"
          >
            <Download className="h-3.5 w-3.5" />
            导出加密词库
          </button>
          <button
            type="button"
            onClick={handleImport}
            className="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-3 py-1.5 font-medium text-stone-700 hover:bg-stone-50"
          >
            <Upload className="h-3.5 w-3.5" />
            导入加密词库
          </button>
        </div>

        <textarea
          value={bundleText}
          onChange={(e) => setBundleText(e.target.value)}
          rows={4}
          placeholder="导出后会在此显示加密 JSON 密文；导入时请将密文粘贴到此框后点击“导入加密词库”。"
          className="mt-2.5 w-full rounded-lg border border-stone-200 bg-stone-50 p-2.5 font-mono text-[11px] text-stone-700 outline-none focus:border-teal-600 focus:bg-white"
        />
      </section>
    </div>
  );
};
