import { createContext, useContext, useEffect, useLayoutEffect, useMemo, useRef } from 'react';
import { useBeforeUnload, useBlocker } from 'react-router-dom';

// Several independently editable forms can share the proposal page. React Router
// supports a single blocker, so the workspace checks all dirty forms together.
export const DirtyForms = createContext<Set<symbol> | null>(null);

export function usePageChanges() {
  const forms = useContext(DirtyForms);
  return useMemo(
    () => ({
      hasChanges: () => Boolean(forms?.size),
      confirmLeave: () => !forms?.size || confirmDiscard(),
    }),
    [forms],
  );
}

function confirmDiscard() {
  return window.confirm(
    'Выйти без сохранения? Несохранённые изменения будут потеряны. Нажмите «Отмена», чтобы продолжить работу.',
  );
}

export function useNavigationGuard() {
  const forms = useRef(new Set<symbol>()).current;
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      forms.size > 0 &&
      (currentLocation.pathname !== nextLocation.pathname || currentLocation.search !== nextLocation.search),
  );
  useEffect(() => {
    if (blocker.state !== 'blocked') return;
    if (confirmDiscard()) blocker.proceed();
    else blocker.reset();
  }, [blocker]);
  useBeforeUnload((event) => {
    if (!forms.size) return;
    event.preventDefault();
    event.returnValue = true;
  });
  function discardAll() {
    if (forms.size && !confirmDiscard()) return false;
    forms.clear();
    return true;
  }
  return { forms, discardAll };
}

export function useUnsavedChanges(dirty: boolean) {
  const forms = useContext(DirtyForms);
  const id = useRef(Symbol()).current;
  useLayoutEffect(() => {
    if (!dirty) return;
    forms?.add(id);
    return () => {
      forms?.delete(id);
    };
  }, [dirty, forms, id]);
  function saved() {
    forms?.delete(id);
  }
  function discard() {
    if (dirty && !confirmDiscard()) return false;
    saved();
    return true;
  }
  return { saved, discard };
}
