"use client";

import { useEffect, useState } from "react";
import { SkillInfo, fetchSkills, fetchSkill, saveSkill, deleteSkill } from "@/lib/api";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@ethan/shared/ui/card";
import { Button } from "@ethan/shared/ui/button";
import { Input } from "@ethan/shared/ui/input";
import { ScrollArea } from "@ethan/shared/ui/scroll-area";
import { WysiwygMarkdownEditor } from "@ethan/shared/components/wysiwyg-markdown-editor";
import { ConfirmDialog } from "@ethan/shared/components/confirm-dialog";
import { Plus, Save, Search, Wrench, Trash2 } from "lucide-react";

export function SkillsView() {
  const [skills, setSkills] = useState<SkillInfo[]>([]);
  const [selectedSkill, setSelectedSkill] = useState<SkillInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [triggers, setTriggers] = useState("");
  const [content, setContent] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<SkillInfo | null>(null);

  useEffect(() => {
    loadSkills();
  }, []);

  async function loadSkills() {
    setLoading(true);
    try {
      const data = await fetchSkills();
      setSkills(data);
    } catch (e) {
      console.error(e);
    } finally {
      setLoading(false);
    }
  }

  function handleSelect(skill: SkillInfo) {
    setSelectedSkill(skill);
    setName(skill.name);
    setDescription(skill.description || "");
    setTriggers(skill.trigger?.join(", ") || "");
    // 列表接口不再返回正文（1.5 MB 让接口慢 5–8 秒），选中时才按需拉取。
    // 先清空，避免残留上一个技能的内容；拉取失败时保持空而不是显示错的内容。
    setContent("");
    fetchSkill(skill.name)
      .then(full => setContent(full.content || ""))
      .catch(e => console.error(e));
  }

  const filteredSkills = skills.filter(skill => {
    if (!searchQuery.trim()) return true;
    const q = searchQuery.toLowerCase();
    return (
      skill.name.toLowerCase().includes(q) ||
      (skill.description || "").toLowerCase().includes(q) ||
      (skill.trigger || []).some(t => t.toLowerCase().includes(q))
    );
  });

  function handleNew() {
    setSelectedSkill(null);
    setName("");
    setDescription("");
    setTriggers("");
    setContent("");
  }

  async function handleSave() {
    if (!name.trim() || !content.trim()) return;
    
    setSaving(true);
    try {
      const triggerList = triggers.split(",").map(t => t.trim()).filter(Boolean);
      await saveSkill({
        name,
        description,
        trigger: triggerList,
        content
      });
      await loadSkills();
      
      // Keep selected
      setSelectedSkill({
        name,
        description,
        trigger: triggerList,
        content
      });
    } catch (e) {
      console.error(e);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="flex flex-1 min-h-0 w-full bg-background border-l border-border/40">
      {/* Sidebar */}
      <div className="w-64 border-r border-border/40 flex flex-col bg-muted/10 min-h-0">
        <div className="p-4 border-b border-border/40 flex items-center justify-between">
          <h2 className="font-semibold flex items-center gap-2">
            <Wrench className="w-4 h-4" />
            Skills
          </h2>
          <Button variant="ghost" size="icon" onClick={handleNew} title="New Skill">
            <Plus className="w-4 h-4" />
          </Button>
        </div>

        <div className="px-3 py-2 border-b border-border/40">
          <div className="relative">
            <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-muted-foreground pointer-events-none" />
            <Input
              value={searchQuery}
              onChange={e => setSearchQuery(e.target.value)}
              placeholder="Search skills..."
              className="pl-8 h-8 text-sm"
            />
          </div>
        </div>

        <ScrollArea className="flex-1">
          <div className="p-2 space-y-2">
            {loading ? (
              <div className="p-4 text-sm text-muted-foreground text-center">Loading skills...</div>
            ) : filteredSkills.length === 0 ? (
              <div className="p-4 text-sm text-muted-foreground text-center">
                {searchQuery.trim() ? "No matching skills." : "No skills found."}
              </div>
            ) : (
              filteredSkills.map(skill => (
                <div
                  key={skill.name}
                  onClick={() => handleSelect(skill)}
                  className={`p-3 rounded-lg cursor-pointer transition-colors border ${
                    selectedSkill?.name === skill.name 
                      ? 'bg-primary/10 border-primary/20' 
                      : 'hover:bg-muted border-transparent'
                  }`}
                >
                  <div className="font-medium text-sm">{skill.name}</div>
                  <div className="text-xs text-muted-foreground mt-1 line-clamp-2">
                    {skill.description || "No description"}
                  </div>
                </div>
              ))
            )}
          </div>
        </ScrollArea>
      </div>

      {/* Main Content */}
      <div className="flex-1 flex flex-col min-h-0">
        <div className="p-4 border-b border-border/40 flex items-center justify-between bg-background">
          <h2 className="font-semibold">
            {selectedSkill ? `Edit Skill: ${selectedSkill.name}` : "Create New Skill"}
          </h2>
          <div className="flex items-center gap-2">
            {selectedSkill && (
              <Button
                variant="outline"
                onClick={() => setDeleteTarget(selectedSkill)}
                size="sm"
                className="gap-2 text-destructive hover:text-destructive"
              >
                <Trash2 className="w-4 h-4" />
                Delete
              </Button>
            )}
            <Button
              onClick={handleSave}
              disabled={saving || !name.trim() || !content.trim()}
              size="sm"
              className="gap-2"
            >
              <Save className="w-4 h-4" />
              {saving ? "Saving..." : "Save Skill"}
            </Button>
          </div>
        </div>

        <ScrollArea className="flex-1 p-6">
          <div className="max-w-3xl mx-auto space-y-6 pb-20">
            <div className="space-y-4">
              <div className="grid gap-2">
                <label className="text-sm font-medium">Name</label>
                <Input 
                  value={name} 
                  onChange={e => setName(e.target.value)} 
                  placeholder="e.g. review-pr" 
                  disabled={!!selectedSkill} // Name is usually the filename, so disabling edit for now
                />
                <p className="text-xs text-muted-foreground">Unique identifier. Used as the filename.</p>
              </div>

              <div className="grid gap-2">
                <label className="text-sm font-medium">Description</label>
                <Input 
                  value={description} 
                  onChange={e => setDescription(e.target.value)} 
                  placeholder="What does this skill do?" 
                />
              </div>

              <div className="grid gap-2">
                <label className="text-sm font-medium">Triggers (comma separated)</label>
                <Input 
                  value={triggers} 
                  onChange={e => setTriggers(e.target.value)} 
                  placeholder="review, pr, review code" 
                />
                <p className="text-xs text-muted-foreground">Words or phrases that will activate this skill in conversation.</p>
              </div>

              <div className="grid gap-2">
                <div className="flex items-center justify-between">
                  <label className="text-sm font-medium">内容 (Content)</label>
                  <span className="text-xs text-muted-foreground">{content.length} 字符</span>
                </div>
                <WysiwygMarkdownEditor
                  value={content}
                  onChange={setContent}
                  placeholder="Instructions for the agent..."
                  ariaLabel="编辑 Skill 内容"
                  minHeight={320}
                />
              </div>
            </div>
          </div>
        </ScrollArea>
      </div>

      <ConfirmDialog
        open={!!deleteTarget}
        title="删除 Skill"
        description={`确定删除 skill "${deleteTarget?.name}" 吗？内置 skill 删除后不会再随重启恢复，可在插件管理页重新启用。`}
        confirmLabel="删除"
        destructive
        onConfirm={async () => {
          if (!deleteTarget) return;
          const r = await deleteSkill(deleteTarget.name);
          if (r.ok) {
            const data = await fetchSkills();
            setSkills(data);
            setSelectedSkill(null);
            setName(""); setDescription(""); setTriggers(""); setContent("");
          } else {
            alert(r.error || "删除失败");
          }
          setDeleteTarget(null);
        }}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  );
}
