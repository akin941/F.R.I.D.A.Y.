"use client";

import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  KNOWLEDGE_SENSITIVITY_LABELS,
  KNOWLEDGE_SOURCE_TYPE_LABELS,
  KNOWLEDGE_SOURCE_TYPES,
} from "@/components/knowledge/labels";
import { uploadError } from "@/components/chat/useComposerAttachments";
import { SaveToKnowledgeDialog, type SavableDocument } from "@/components/knowledge/SaveToKnowledgeDialog";
import { fetchAttachmentStatus, trashAttachment, uploadAttachment } from "@/lib/api/attachments";
import { ApiError, apiPostForm, apiPostJson, errorMessage } from "@/lib/api-client";
import { DEFAULT_LIMITS, prepareUpload } from "@/lib/attachments/files";
import { useWorkspace } from "@/contexts/workspace-context";
import { tr } from "@/lib/i18n/tr";
import { TRASH_RETENTION_DAYS_DEFAULT } from "@/lib/trash";
import type {
  ApiAttachmentLimits,
  ApiKnowledgeDocument,
  KnowledgeSensitivity,
  KnowledgeSourceType,
} from "@/types/api";

const pdfCopy = tr.knowledge.pdf;
const isPdf = (file: File | null) => file !== null && /\.pdf$/i.test(file.name);

function pdfError(err: unknown): string {
  // The chat's text for a scan suggests adding a picture, which is no use here.
  if (err instanceof ApiError && err.body.reason === "no_text") return pdfCopy.noText;
  return uploadError(err).error;
}

/**
 * A new document: pasted text, a page or a text file go to the knowledge API
 * as they are. A PDF (Phase 22 D9) takes the attachment route, which reads its
 * text in a contained process, and then the same dialog as in the chat; it is
 * offered only where `GET /attachments/status` says so.
 */
export function KnowledgeCreateForm({
  workspaceId,
  personal,
  onCreated,
  onStored,
  onStoredClosed,
  onCancel,
}: {
  workspaceId: string;
  /** Attachments, and so PDF, exist only in the personal workspace. */
  personal: boolean;
  onCreated: (document: ApiKnowledgeDocument) => void;
  /** A PDF's text was stored. */
  onStored: () => void;
  /** ... and the dialog has closed: this form is gone, so focus goes elsewhere. */
  onStoredClosed: () => void;
  onCancel: () => void;
}) {
  const [sourceType, setSourceType] = useState<KnowledgeSourceType>("pasted_text");
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const [sourceUrl, setSourceUrl] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [sensitivity, setSensitivity] = useState<KnowledgeSensitivity>("normal");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pdfLimits, setPdfLimits] = useState<ApiAttachmentLimits | null>(null);
  const [uploaded, setUploaded] = useState<SavableDocument | null>(null);
  const uploadRef = useRef<AbortController | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const storedRef = useRef(false);
  const { trashRetentionDays } = useWorkspace();

  const askForPdf = personal && sourceType === "file_upload";
  useEffect(() => {
    if (!askForPdf) return;
    let stale = false;
    fetchAttachmentStatus(workspaceId, false)
      .then((status) => {
        if (!stale) setPdfLimits(status.pdf_enabled ? status.limits : null);
      })
      // Turned off, not the owner, or unknown: text files only.
      .catch(() => undefined);
    return () => {
      stale = true;
    };
  }, [askForPdf, workspaceId]);
  useEffect(() => () => uploadRef.current?.abort(), []);

  const pdf = sourceType === "file_upload" && pdfLimits !== null && isPdf(file);

  /** The file served only this form; the saved text is its own copy. */
  function discard(id: string) {
    // Best effort: an unused attachment moves to the trash by itself.
    void trashAttachment(workspaceId, id).catch(() => undefined);
  }

  async function uploadPdf(source: File) {
    const controller = new AbortController();
    uploadRef.current = controller;
    setSubmitting(true);
    try {
      const prepared = await prepareUpload(source, "document", { ...DEFAULT_LIMITS, ...pdfLimits });
      const row = await uploadAttachment(workspaceId, prepared, controller.signal);
      if (controller.signal.aborted) discard(row.id);
      else setUploaded({ id: row.id, label: row.label, truncated: row.truncated });
    } catch (err) {
      if (!controller.signal.aborted) setError(pdfError(err));
    } finally {
      if (!controller.signal.aborted) setSubmitting(false);
    }
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);

    if (sourceType === "file_upload" && !file) {
      setError("Yüklenecek bir dosya seç.");
      return;
    }
    if (pdf && file) {
      await uploadPdf(file);
      return;
    }

    setSubmitting(true);
    try {
      let document: ApiKnowledgeDocument;
      if (sourceType === "pasted_text") {
        document = await apiPostJson<ApiKnowledgeDocument>(
          "/api/knowledge/documents/pasted-text",
          { workspace: workspaceId, title, content, sensitivity },
        );
      } else if (sourceType === "url") {
        document = await apiPostJson<ApiKnowledgeDocument>("/api/knowledge/documents/url", {
          workspace: workspaceId,
          title,
          source_url: sourceUrl,
          sensitivity,
        });
      } else {
        const formData = new FormData();
        formData.set("workspace", workspaceId);
        formData.set("title", title);
        formData.set("file", file as File);
        formData.set("sensitivity", sensitivity);
        document = await apiPostForm<ApiKnowledgeDocument>(
          "/api/knowledge/documents/file-upload",
          formData,
        );
      }
      onCreated(document);
      setTitle("");
      setContent("");
      setSourceUrl("");
      setFile(null);
    } catch (err) {
      setError(errorMessage(err, "Belge oluşturulamadı."));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Yeni belge</CardTitle>
      </CardHeader>
      <form onSubmit={handleSubmit}>
        <CardContent className="flex flex-col gap-3">
          {error ? (
            <Alert variant="destructive" role="alert">
              <AlertDescription>{error}</AlertDescription>
            </Alert>
          ) : null}
          <div className="flex flex-col gap-2">
            <Label htmlFor="create-knowledge-source-type">Kaynak</Label>
            <Select
              value={sourceType}
              onValueChange={(value) => setSourceType(value as KnowledgeSourceType)}
            >
              <SelectTrigger id="create-knowledge-source-type" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {KNOWLEDGE_SOURCE_TYPES.map((type) => (
                  <SelectItem key={type} value={type}>
                    {KNOWLEDGE_SOURCE_TYPE_LABELS[type]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="flex flex-col gap-2">
            <Label htmlFor="create-knowledge-title">Başlık</Label>
            <Input
              id="create-knowledge-title"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              required={!pdf}
            />
          </div>
          {sourceType === "pasted_text" ? (
            <div className="flex flex-col gap-2">
              <Label htmlFor="create-knowledge-content">İçerik</Label>
              <Textarea
                id="create-knowledge-content"
                value={content}
                onChange={(e) => setContent(e.target.value)}
                required
              />
            </div>
          ) : null}
          {sourceType === "url" ? (
            <div className="flex flex-col gap-2">
              <Label htmlFor="create-knowledge-url">URL</Label>
              <Input
                id="create-knowledge-url"
                type="url"
                value={sourceUrl}
                onChange={(e) => setSourceUrl(e.target.value)}
                required
              />
            </div>
          ) : null}
          {sourceType === "file_upload" ? (
            <div className="flex flex-col gap-2">
              <Label htmlFor="create-knowledge-file">Dosya</Label>
              <Input
                id="create-knowledge-file"
                ref={fileRef}
                type="file"
                accept={`.txt,.md,text/plain,text/markdown${pdfLimits ? ",.pdf,application/pdf" : ""}`}
                aria-describedby={pdf ? "create-knowledge-pdf" : undefined}
                onChange={(e) => setFile(e.target.files?.[0] ?? null)}
              />
              {pdf ? (
                <p id="create-knowledge-pdf" className="text-xs text-muted-foreground">
                  {pdfCopy.hint(trashRetentionDays ?? TRASH_RETENTION_DAYS_DEFAULT)}
                </p>
              ) : null}
            </div>
          ) : null}
          {/* Chosen in the dialog for a PDF, where the default is private. */}
          {pdf ? null : (
            <div className="flex flex-col gap-2">
              <Label htmlFor="create-knowledge-sensitivity">Gizlilik</Label>
              <Select
                value={sensitivity}
                onValueChange={(value) => setSensitivity(value as KnowledgeSensitivity)}
              >
                <SelectTrigger id="create-knowledge-sensitivity" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="normal">{KNOWLEDGE_SENSITIVITY_LABELS.normal}</SelectItem>
                  <SelectItem value="private">{KNOWLEDGE_SENSITIVITY_LABELS.private}</SelectItem>
                </SelectContent>
              </Select>
            </div>
          )}
        </CardContent>
        <CardFooter className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={onCancel} disabled={submitting}>İptal</Button>
          <Button type="submit" disabled={submitting}>
            {pdf
              ? submitting
                ? pdfCopy.reading
                : pdfCopy.next
              : submitting
                ? "Oluşturuluyor…"
                : "Belge oluştur"}
          </Button>
        </CardFooter>
      </form>
      {/* Outside the form: a submit in the dialog would bubble to it. */}
      {uploaded ? (
        <SaveToKnowledgeDialog
          workspaceId={workspaceId}
          source={uploaded}
          suggestedTitle={title.trim() || uploaded.label}
          onSaved={() => {
            storedRef.current = true;
            discard(uploaded.id);
            setUploaded(null);
            onStored();
          }}
          onClose={() => {
            discard(uploaded.id);
            setUploaded(null);
          }}
          onClosed={() => {
            if (storedRef.current) onStoredClosed();
            else fileRef.current?.focus();
          }}
        />
      ) : null}
    </Card>
  );
}
