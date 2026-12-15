import { useEffect, useRef, useState, type FormEvent } from 'react';
import { api, ApiError, useUser, type Round } from './api';
import { useUnsavedChanges } from './navigation';
import { isOpen, missingFields, requiredFields, type Content, type Proposal } from './proposal-model';

export type EditorProps = {
  round: Round;
  proposal?: Proposal;
  onCancel: () => void;
  onSaved: (id: string, notice: string, error?: string) => void;
};

type Saved = Pick<Proposal, 'id' | 'status' | 'version'> & { unchanged?: boolean };

function initialContent(proposal: Proposal | undefined, userId: string): Content {
  const version = proposal?.current_version;
  return {
    title: version?.title ?? '',
    abstract: version?.abstract ?? '',
    public_description: version?.public_description ?? '',
    audience: version?.audience ?? '',
    benefit: version?.benefit ?? '',
    format: version?.format ?? '',
    duration_minutes: version?.duration_minutes ?? null,
    language: version?.language ?? '',
    authors: version?.authors.includes(userId) ? version.authors : [userId, ...(version?.authors ?? [])],
  };
}

export function useProposalEditor({ round, proposal, onCancel, onSaved }: EditorProps) {
  const user = useUser();
  const draft = !proposal || proposal.status === 'draft';
  const [late, setLate] = useState(() => !isOpen(round));
  const [content, setContent] = useState(() => initialContent(proposal, user.id));
  const [names, setNames] = useState<Record<string, string>>({
    ...proposal?.names,
    [user.id]: user.display_name,
  });
  const [email, setEmail] = useState('');
  const [authorError, setAuthorError] = useState('');
  const [error, setError] = useState('');
  const [checking, setChecking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [validating, setValidating] = useState(false);
  const [staleId, setStaleId] = useState('');
  const [latest, setLatest] = useState<Proposal>();
  const staleNotice = useRef<HTMLElement>(null);
  const missing = missingFields(content);
  const disabled = busy || checking || !!staleId;
  const initial = initialContent(proposal, user.id);
  const changed =
    !!(proposal && !proposal.current_version.authors.includes(user.id)) ||
    Boolean(content.committee_notes?.trim()) ||
    requiredFields.some((key) =>
      key === 'duration_minutes'
        ? initial[key] !== content[key]
        : initial[key].trim() !== content[key].trim(),
    ) ||
    initial.authors.length !== content.authors.length ||
    initial.authors.some((id, i) => content.authors[i] !== id);
  const guard = useUnsavedChanges(changed || Boolean(email));
  const openLatest = () => {
    if (guard.discard()) onSaved(staleId, '');
  };
  const leave = () => {
    if (guard.discard()) onCancel();
  };
  useEffect(() => {
    if (staleId) staleNotice.current?.focus();
  }, [staleId]);

  async function compareLatest(id: string) {
    setStaleId(id);
    setBusy(true);
    setError('');
    try {
      setLatest(await api<Proposal>(`/api/proposals/${id}`));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Не удалось загрузить текущую версию.');
    } finally {
      setBusy(false);
    }
  }

  async function addAuthor() {
    if (!email.trim() || disabled) return;
    if (content.authors.length >= 50) {
      setAuthorError('В заявке может быть до 50 авторов.');
      return;
    }
    setAuthorError('');
    setChecking(true);
    try {
      const person = await api<{ id: string; display_name: string }>('/auth/coauthors/resolve', 'POST', {
        email: email.trim(),
        edition_id: round.edition_id,
      });
      if (content.authors.includes(person.id)) {
        setAuthorError('Этот участник уже указан среди авторов.');
        return;
      }
      setNames((prev) => ({ ...prev, [person.id]: person.display_name }));
      setContent((prev) => ({ ...prev, authors: [...prev.authors, person.id] }));
      setEmail('');
    } catch (reason) {
      setAuthorError(reason instanceof Error ? reason.message : 'Не удалось найти соавтора.');
    } finally {
      setChecking(false);
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled) return;
    setError('');
    const submit = draft && (event.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'submit';
    if (proposal && !submit && !changed) return;
    const requireComplete = submit || !draft;
    setValidating(requireComplete);
    if (requireComplete && missing.length) {
      document.getElementById(`proposal-${missing[0]}`)?.focus();
      return;
    }
    const duration = content.duration_minutes;
    if (duration !== null && (!Number.isSafeInteger(duration) || duration <= 0 || duration > 1440)) {
      setError('Укажите длительность в минутах целым числом от 1 до 1440.');
      document.getElementById('proposal-duration_minutes')?.focus();
      return;
    }
    if (email.trim()) {
      setAuthorError('Добавьте соавтора или очистите поле почты.');
      document.getElementById('proposal-email')?.focus();
      return;
    }
    if (!isOpen(round) && !late) {
      setLate(true);
      setError(
        draft
          ? 'Срок подачи истёк. Приём заявок закрыт.'
          : 'Приём завершён. Теперь правки нужно согласовать с комитетом.',
      );
      return;
    }
    if (draft && late) return;

    setBusy(true);
    let saved: Saved | undefined;
    try {
      const payload = {
        ...content,
        // A speaker cannot read previous committee materials. Omit blank replacements.
        committee_notes: content.committee_notes?.trim() || undefined,
        base_version: proposal?.version,
        expected_status: proposal?.status,
      };
      saved = proposal
        ? changed
          ? await api<Saved>(`/api/proposals/${proposal.id}/content`, 'PUT', payload)
          : proposal
        : await api<Saved>(`/api/rounds/${round.id}/proposals`, 'POST', payload);
      if (submit) {
        await api(`/api/proposals/${saved.id}/submit`, 'POST', { version: saved.version });
      }
      const notice = submit
        ? 'Заявка подана.'
        : saved.unchanged
          ? 'Изменений нет. Текущая версия сохранена.'
          : draft
            ? 'Черновик сохранён.'
            : saved.status === 'revision_pending'
              ? 'Правки отправлены на согласование.'
              : 'Новая версия сохранена.';
      guard.saved();
      onSaved(saved.id, notice);
    } catch (reason) {
      const message =
        reason instanceof Error ? reason.message : 'Не удалось сохранить заявку. Повторите попытку.';
      const id = saved?.id ?? proposal?.id;
      if (id && reason instanceof ApiError && reason.status === 409) {
        await compareLatest(id);
      } else if (saved) {
        // Continue from the existing draft even when submission failed after creation.
        guard.saved();
        onSaved(saved.id, '', `Не удалось подтвердить подачу. ${message}`);
      } else setError(message);
    } finally {
      setBusy(false);
    }
  }

  return {
    user,
    proposal,
    round,
    draft,
    late,
    content,
    setContent,
    names,
    email,
    setEmail,
    authorError,
    setAuthorError,
    checking,
    busy,
    validating,
    staleId,
    latest,
    staleNotice,
    missing,
    disabled,
    changed,
    leave,
    openLatest,
    compareLatest,
    addAuthor,
    save,
    error,
  };
}

export type Editor = ReturnType<typeof useProposalEditor>;
