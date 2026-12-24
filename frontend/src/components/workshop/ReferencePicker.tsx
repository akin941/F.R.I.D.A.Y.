"use client";

import { useId, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ImagePlus, Images, X } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { fetchImages, imageUrl } from "@/lib/api/media";
import { errorMessage } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";
import { queryKeys } from "@/lib/query/keys";
import { referenceFromMedia, referenceImageUrl, trashReference, uploadReference } from "@/lib/workshop/api";
import { ACCEPTED_TYPES, UndecodableImageError, encodeImage } from "@/lib/workshop/encode-image";
import type { WorkshopReference } from "@/lib/workshop/types";

const copy = tr.workshop.picture;

/**
 * "Görsel ekle" (Phase 7b D8/D12, ADR-027 decisions 5 and 7): the owner
 * picks a PNG, JPEG or WebP picture; the page re-encodes it
 * (`encode-image.ts`: upright, long side ≤ 2048, metadata gone) and posts
 * the result as a `FormData` body to Friday's own BFF -- the encoder's
 * output is never put on a DOM property. A file the browser cannot decode
 * (HEIC, a broken file) shows a fixed message and nothing is uploaded. The
 * thumbnail is an `<img>` of the BFF image route after the upload, never a
 * data or object URL. "Bu görsel bulut modeline gidebilir" is off by
 * default: a picture stays on local models unless the owner allows it.
 * Uploading costs nothing; only "Gönder" starts a (paid) call.
 *
 * "Görseller'den seç" (Phase 7b branch 5, D8) lists the owner's generated
 * images (the existing `/api/media/images`, thumbnails as `<img>` of the
 * media BFF route) and copies the chosen one into a picture through
 * `POST references/from-media` -- nothing is decoded or re-encoded here;
 * the backend reads it through media's own service and sanitises it again.
 * WebP images cannot be used (PNG/JPEG only) and are shown disabled.
 */
export function ReferencePicker({
  workspaceId,
  value,
  onChange,
  disabled = false,
  vision,
}: {
  workspaceId?: string;
  value: WorkshopReference | null;
  onChange: (reference: WorkshopReference | null) => void;
  disabled?: boolean;
  vision?: { local: boolean; any: boolean };
}) {
  const [cloud, setCloud] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState("");
  const [mediaOpen, setMediaOpen] = useState(false);
  const mediaHeadingId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const cloudHintId = useId();
  const noVision = vision !== undefined && !vision.local && !vision.any;
  const classHint =
    vision === undefined || noVision
      ? null
      : !cloud && !vision.local
        ? copy.noLocalVision
        : cloud && !vision.any
          ? copy.noCloudVision
          : null;

  async function picked(file: File | undefined) {
    if (!file) return;
    setBusy(true);
    setError(null);
    setStatus("");
    try {
      let encoded;
      try {
        encoded = await encodeImage(file);
      } catch (err) {
        if (err instanceof UndecodableImageError) {
          setError(copy.undecodable);
          return;
        }
        throw err;
      }
      const form = new FormData();
      form.append("image", encoded.blob, encoded.type === "image/png" ? "reference.png" : "reference.jpg");
      form.append("provider_class", cloud ? "any" : "local");
      onChange(await uploadReference(form, workspaceId));
      setStatus(copy.added);
    } catch (err) {
      setError(errorMessage(err, copy.failed));
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  }

  /** Copy a generated image into a picture (no model call). */
  async function pickMedia(imageId: string) {
    setBusy(true);
    setError(null);
    setStatus("");
    try {
      onChange(await referenceFromMedia(imageId, cloud ? "any" : "local", workspaceId));
      setStatus(copy.added);
      setMediaOpen(false);
    } catch (err) {
      setError(errorMessage(err, copy.failed));
    } finally {
      setBusy(false);
    }
  }

  /**
   * "Görseli çıkar": the picture leaves the box at once and the unused
   * upload moves to the trash (ADR-009; it still counts toward the day's
   * uploads and the storage cap until purged, D8). A failed trash is shown
   * but does not bring the picture back -- retention trashes it anyway.
   */
  async function remove(picture: WorkshopReference) {
    onChange(null);
    setError(null);
    setStatus(copy.removed);
    if (picture.build !== null) return; // already a build's: it follows that build
    try {
      await trashReference(picture.id, workspaceId);
    } catch (err) {
      setError(errorMessage(err, copy.removeFailed));
    }
  }

  const thumbnail = value ? referenceImageUrl(value.id) : null;

  return (
    <div className="flex flex-col gap-2" data-testid="workshop-reference-picker">
      <p className="sr-only" aria-live="polite" data-testid="workshop-reference-status">
        {busy ? copy.uploading : status}
      </p>
      {value && thumbnail ? (
        <div className="flex items-center gap-3 rounded-md border p-2">
          {/* eslint-disable-next-line @next/next/no-img-element -- an owner-only BFF image route, never optimised or cached */}
          <img
            src={thumbnail}
            alt={copy.alt}
            width={64}
            height={64}
            className="size-16 rounded object-contain"
            data-testid="workshop-reference-thumbnail"
          />
          <div className="flex flex-1 flex-col gap-0.5 text-xs text-muted-foreground">
            <span>{copy.dimensions(value.width, value.height)}</span>
            <span data-testid="workshop-reference-class">
              {value.provider_class === "any" ? copy.cloudAllowed : copy.localOnly}
            </span>
            <span>{copy.newOnly}</span>
          </div>
          <Button type="button" variant="ghost" size="sm" onClick={() => void remove(value)} disabled={disabled}>
            <X aria-hidden />
            {copy.remove}
          </Button>
        </div>
      ) : (
        <div className="flex flex-col gap-1.5">
          <div className="flex flex-wrap items-center gap-3">
            {/* Not a control of its own: the button below is the only one
                (keyboard and screen readers reach the picker through it). */}
            <input
              ref={inputRef}
              type="file"
              accept={ACCEPTED_TYPES}
              className="sr-only"
              tabIndex={-1}
              aria-hidden="true"
              disabled={disabled || busy || noVision}
              onChange={(event) => void picked(event.target.files?.[0])}
              data-testid="workshop-reference-input"
            />
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={disabled || busy || noVision}
              onClick={() => inputRef.current?.click()}
            >
              <ImagePlus aria-hidden />
              {busy ? copy.uploading : copy.add}
            </Button>
            {workspaceId ? (
              <Button
                type="button"
                variant="outline"
                size="sm"
                aria-expanded={mediaOpen}
                disabled={disabled || busy || noVision}
                onClick={() => setMediaOpen((open) => !open)}
                data-testid="workshop-reference-from-media"
              >
                <Images aria-hidden />
                {copy.fromMedia}
              </Button>
            ) : null}
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                role="switch"
                aria-checked={cloud}
                aria-describedby={cloudHintId}
                className="size-4 accent-primary"
                checked={cloud}
                disabled={disabled || busy || noVision}
                onChange={(event) => setCloud(event.target.checked)}
              />
              {copy.cloud}
            </label>
          </div>
          <p id={cloudHintId} className="text-xs text-muted-foreground">
            {copy.cloudHint}
          </p>
          {noVision ? <p className="text-xs text-muted-foreground">{copy.noVision}</p> : null}
          {mediaOpen && workspaceId ? (
            <MediaChooser
              workspaceId={workspaceId}
              headingId={mediaHeadingId}
              disabled={disabled || busy}
              onPick={(id) => void pickMedia(id)}
              onClose={() => setMediaOpen(false)}
            />
          ) : null}
          {classHint ? <p className="text-xs text-muted-foreground">{classHint}</p> : null}
        </div>
      )}
      {error ? (
        <Alert variant="destructive" role="alert">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
    </div>
  );
}

function MediaChooser({
  workspaceId,
  headingId,
  disabled,
  onPick,
  onClose,
}: {
  workspaceId: string;
  headingId: string;
  disabled: boolean;
  onPick: (imageId: string) => void;
  onClose: () => void;
}) {
  const images = useQuery({
    queryKey: queryKeys.workshopMediaChooser(workspaceId),
    queryFn: () => fetchImages(workspaceId),
  });
  const live = images.data?.images.filter((image) => image.deleted_at === null) ?? [];
  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-2 rounded-md border p-2"
      data-testid="workshop-media-chooser"
    >
      <div className="flex items-center justify-between gap-2">
        <h3 id={headingId} className="text-sm font-medium">
          {copy.fromMediaHeading}
        </h3>
        <Button type="button" variant="ghost" size="sm" onClick={onClose}>
          {copy.fromMediaClose}
        </Button>
      </div>
      {images.isError ? <p className="text-xs text-destructive">{copy.fromMediaFailed}</p> : null}
      {images.data && live.length === 0 ? (
        <p className="text-xs text-muted-foreground">{copy.fromMediaEmpty}</p>
      ) : null}
      {live.some((image) => image.content_type === "image/webp") ? (
        <p className="text-xs text-muted-foreground">{copy.fromMediaWebp}</p>
      ) : null}
      <ul className="grid grid-cols-4 gap-2">
        {live.map((image, index) => {
          const thumbnail = imageUrl(image.id);
          if (!thumbnail) return null;
          const webp = image.content_type === "image/webp";
          return (
            <li key={image.id}>
              <button
                type="button"
                className="block w-full rounded border p-0.5 disabled:opacity-40"
                disabled={disabled || webp}
                aria-label={copy.fromMediaPick(index + 1)}
                onClick={() => onPick(image.id)}
                data-testid="workshop-media-choice"
              >
                {/* eslint-disable-next-line @next/next/no-img-element -- an owner-only BFF image route, never optimised or cached */}
                <img
                  src={thumbnail}
                  alt={copy.fromMediaAlt(index + 1)}
                  width={64}
                  height={64}
                  className="aspect-square w-full rounded object-cover"
                />
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
