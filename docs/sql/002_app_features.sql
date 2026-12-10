-- =====================================================================================
-- Features parametrizables del caso (base para membresía).
-- Admin enciende/apaga módulos; usuarios normales no los ven y el backend no consume IA.
-- Cómo correrlo: SQL Editor de Supabase → pegar → Run.
-- =====================================================================================

begin;

create table if not exists public.app_features (
  key text primary key,
  label text not null,
  description text not null default '',
  category text not null default 'caso',
  -- Reserva para membresía (free / standard / premium…). Por ahora no filtra; solo enabled.
  min_plan text not null default 'free',
  enabled boolean not null default true,
  sort_order int not null default 0,
  updated_at timestamptz not null default now()
);

drop trigger if exists app_features_updated_at on public.app_features;
create trigger app_features_updated_at before update on public.app_features
  for each row execute function public.set_updated_at();

insert into public.app_features (key, label, description, category, sort_order, enabled) values
  ('caso.ai_overview', 'AI Overview', 'Resumen automático del caso con IA al abrir el expediente.', 'caso', 10, true),
  ('caso.chat_ia', 'Chat con IA', 'Asistente de chat sobre el caso (consume tokens).', 'caso', 20, true),
  ('caso.planeacion_ia', 'Planeación con IA', 'Propuestas y sugerencias de plan de trabajo / entrevistas.', 'caso', 30, true),
  ('caso.analisis_riesgo', 'Análisis de riesgo', 'Pestaña Análisis de Riesgo y lienzo de vínculos.', 'caso', 40, true),
  ('caso.investigacion', 'Investigacion (fuentes / ERP)', 'Pestana Investigacion: tablero de fuentes, cruces de info, patrones extranos y ERP/SAD simulado.', 'caso', 45, true),
  ('caso.cierre_ia', 'Cierre / causa raíz IA', 'Sugerencias de causa raíz y propuestas de cierre con IA.', 'caso', 50, true),
  ('caso.export_ppt', 'Exportar PPT', 'Exportación del caso a presentación PowerPoint.', 'caso', 60, true)
on conflict (key) do nothing;

alter table public.app_features enable row level security;
revoke all on table public.app_features from anon;
grant select on table public.app_features to authenticated;
grant update on table public.app_features to authenticated;

drop policy if exists "app_features lectura" on public.app_features;
create policy "app_features lectura" on public.app_features
  for select to authenticated using (true);

drop policy if exists "app_features edicion admin" on public.app_features;
create policy "app_features edicion admin" on public.app_features
  for update to authenticated using (public.es_admin()) with check (public.es_admin());

commit;
