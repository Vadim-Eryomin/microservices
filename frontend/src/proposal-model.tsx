import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ArrowLeft } from 'lucide-react';
import type { Round } from './api';

export type Content = {
  title: string;
  abstract: string;
  public_description: string;
  audience: string;
  benefit: string;
  format: string;
  duration_minutes: number | null;
  language: string;
  authors: string[];
  committee_notes?: string;
};

export type Version = Content & {
  discussion_allowed?: boolean;
  version: number;
  base_version: number | null;
  approval: 'approved' | 'pending' | 'rejected';
  created_at: string;
};

export type Review = {
  reviewer_id: string;
  version: number;
  scores: Record<string, number>;
  justification: string;
  created_at: string;
  counted?: boolean;
};

export type Decision = {
  id: string;
  version: number;
  outcome: 'accepted' | 'rejected' | 'revision_requested';
  speaker_feedback: string;
  created_at: string;
  published_at: string | null;
  counted_reviews?: Review[] | null;
};

export type Proposal = {
  id: string;
  demo_delivery: boolean;
  role: 'speaker' | 'reviewer' | 'coordinator';
  speaker_id: string;
  round: Round;
  names: Record<string, string>;
  status: string;
  changes_locked?: boolean;
  acceptance_conflict?: boolean;
  acceptance_candidates?: { id: string; title: string; status: string }[];
  confirmation_deadline: string | null;
  updated_at: string;
  version: number;
  approved_version: number;
  current_version: Version;
  versions: Version[];
  messages: {
    author_id: string | null;
    version: number;
    visibility: 'internal' | 'speaker';
    body: string;
    created_at: string;
  }[];
  completed_reviews?: number;
  conflicts?: { reviewer_id: string; reason: string }[];
  assignments?: { reviewer_id: string; status: 'assigned' | 'removed'; assigned_at: string }[];
  reviews?: Review[];
  decisions?: Decision[];
  notifications?: {
    decision_id: string;
    status: string;
    attempts: number;
    sent_at: string | null;
    next_attempt_at: string | null;
  }[];
  organizer_notifications?: { proposal_id: string; created_at: string }[];
  participation?: { state: string; updated_at: string } | null;
};

export type Command = {
  path: string;
  method?: 'POST' | 'DELETE';
  body?: unknown;
  success: string;
  leave?: boolean;
};

export type ActionProps = {
  proposal: Proposal;
  run: (command: Command) => Promise<boolean>;
  busy: boolean;
};

export function isOpen(round: Round) {
  return round.status === 'open' && Date.parse(round.deadline) > Date.now();
}

export function authorNames(proposal: Proposal, version: Content) {
  return version.authors
    .map((id) => proposal.names[id] || (id === proposal.speaker_id ? 'Спикер' : 'Соавтор'))
    .join(', ');
}

export const fields = {
  title: 'Название доклада',
  abstract: 'Аннотация',
  public_description: 'Публичное описание',
  audience: 'Аудитория',
  benefit: 'Практическая польза',
  format: 'Формат',
  duration_minutes: 'Длительность',
  language: 'Язык',
};

export const requiredFields = Object.keys(fields) as (keyof typeof fields)[];

export function missingFields(content: Content) {
  return requiredFields.filter((key) =>
    key === 'duration_minutes'
      ? !Number.isInteger(content[key]) || (content[key] ?? 0) <= 0 || (content[key] ?? 0) > 1440
      : !content[key]?.trim(),
  );
}

export function BackLink() {
  const [params] = useSearchParams();
  const role = params.get('role');
  const list = role === 'coordinator' || role === 'reviewer' ? `/proposals?role=${role}` : '/proposals';
  return (
    <Link to={list} className="proposal-back">
      <ArrowLeft size={16} />К заявкам
    </Link>
  );
}

export function ConfirmAction({
  label,
  confirm,
  detail,
  onConfirm,
  busy,
  small = false,
  danger = true,
}: {
  label: string;
  confirm: string;
  detail: string;
  onConfirm: () => Promise<boolean>;
  busy: boolean;
  small?: boolean;
  danger?: boolean;
}) {
  const [asking, setAsking] = useState(false);
  if (!asking)
    return (
      <button
        type="button"
        className={`btn${small ? ' small' : ''}${danger ? ' danger' : ''}`}
        disabled={busy}
        onClick={() => setAsking(true)}
      >
        {label}
      </button>
    );
  return (
    <div className="proposal-confirm" role="group" aria-label={label}>
      <p>{detail}</p>
      <div className="actions">
        <button
          type="button"
          className={`btn small ${danger ? 'danger' : 'primary'}`}
          disabled={busy}
          onClick={async () => {
            if (await onConfirm()) setAsking(false);
          }}
        >
          {confirm}
        </button>
        <button type="button" className="btn small" disabled={busy} onClick={() => setAsking(false)}>
          Отмена
        </button>
      </div>
    </div>
  );
}

export const outcomes = {
  accepted: 'Доклад принят',
  rejected: 'Доклад отклонён',
  revision_requested: 'Нужна доработка',
};
