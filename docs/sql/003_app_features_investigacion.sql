-- =====================================================================================
-- Feature: modulo Investigacion (fuentes, cruces, patrones, ERP/SAD)
-- Supabase SQL Editor → pegar → Run
-- =====================================================================================

insert into public.app_features (key, label, description, category, sort_order, enabled) values
  (
    'caso.investigacion',
    'Investigacion (fuentes / ERP)',
    'Pestana Investigacion: tablero de fuentes, cruces de info, patrones extranos y ERP/SAD simulado.',
    'caso',
    45,
    true
  )
on conflict (key) do update set
  label = excluded.label,
  description = excluded.description,
  sort_order = excluded.sort_order,
  updated_at = now();
