import { useQuery } from '@tanstack/react-query';
import { supabase } from '../../lib/supabase';
import { unwrap } from '../../lib/api';

/**
 * The active ingredients, by name. `pvOnly` leaves the product watch lane out (migration 0117): a pack is
 * pharmacovigilance's. A Telegram subscription lists every ingredient, since the lane's own people subscribe to
 * theirs by name.
 */
export function useIngredientList(opts: { pvOnly?: boolean } = {}) {
  const pvOnly = opts.pvOnly === true;
  return useQuery({
    queryKey: ['ingredient-list', pvOnly ? 'pv' : 'all'],
    staleTime: 5 * 60_000,
    queryFn: async () => {
      const rows =
        unwrap<{ id: string; inn_en: string; lane: string }[] | null>(
          await supabase.from('ingredient').select('id,inn_en,lane').eq('active', true).order('inn_en'),
        ) ?? [];
      return rows.filter((r) => !pvOnly || r.lane !== 'watch').map((r) => ({ id: r.id, inn_en: r.inn_en }));
    },
  });
}
