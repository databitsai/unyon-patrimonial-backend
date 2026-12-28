-- =====================================================================================
-- Predicciones de fraude: expedientes de análisis, sus documentos y la feature del módulo.
-- Los archivos viven en GCS (fraude/<analisis>/<documento>/<archivo>); aquí solo metadatos y resultados.
-- Supabase SQL Editor → pegar → Run. Re-ejecutable.
-- =====================================================================================

begin;

create table if not exists public.fraud_analyses (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  context text not null default '',
  -- Opcional: liga el expediente a un caso de la plataforma.
  case_id uuid references public.cases(id) on delete set null,
  status text not null default 'borrador' check (status in ('borrador', 'prediciendo', 'lista', 'error')),
  score integer check (score between 0 and 100),
  level text check (level in ('bajo', 'medio', 'alto', 'critico')),
  result jsonb,
  error text,
  prompt_version text,
  model text,
  predicted_at timestamptz,
  created_by uuid,
  created_by_name text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists fraud_analyses_created_idx on public.fraud_analyses (created_at desc);

create table if not exists public.fraud_documents (
  id uuid primary key default gen_random_uuid(),
  analysis_id uuid not null references public.fraud_analyses(id) on delete cascade,
  file_name text not null,
  storage_path text not null,
  mime_type text not null default 'application/octet-stream',
  file_size_bytes bigint not null default 0,
  declared_type text not null default 'auto',
  detected_type text,
  status text not null default 'pendiente'
    check (status in ('pendiente', 'procesando', 'listo', 'error', 'no_soportado')),
  text_chars integer,
  text_truncated boolean not null default false,
  ocr_engine text,
  analysis jsonb,
  error text,
  prompt_version text,
  uploaded_by uuid,
  uploaded_by_name text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists fraud_documents_analysis_idx on public.fraud_documents (analysis_id, created_at);

drop trigger if exists fraud_analyses_updated_at on public.fraud_analyses;
create trigger fraud_analyses_updated_at before update on public.fraud_analyses
  for each row execute function public.set_updated_at();
drop trigger if exists fraud_documents_updated_at on public.fraud_documents;
create trigger fraud_documents_updated_at before update on public.fraud_documents
  for each row execute function public.set_updated_at();

-- Mismo criterio que el resto de tablas sensibles: nada para anon; con sesión, el backend valida el rol.
do $$
declare t text;
begin
  foreach t in array array['fraud_analyses', 'fraud_documents'] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on table public.%I from anon', t);
    execute format('grant select, insert, update, delete on table public.%I to authenticated', t);
    execute format('drop policy if exists "%s lectura" on public.%I', t, t);
    execute format('create policy "%s lectura" on public.%I for select to authenticated using (true)', t, t);
    execute format('drop policy if exists "%s alta" on public.%I', t, t);
    execute format('create policy "%s alta" on public.%I for insert to authenticated with check (true)', t, t);
    execute format('drop policy if exists "%s actualizacion" on public.%I', t, t);
    execute format('create policy "%s actualizacion" on public.%I for update to authenticated using (true) with check (true)', t, t);
    execute format('drop policy if exists "%s borrado" on public.%I', t, t);
    execute format('create policy "%s borrado" on public.%I for delete to authenticated using (true)', t, t);
  end loop;
end $$;

insert into public.app_features (key, label, description, category, sort_order, enabled) values
  (
    'app.predicciones_fraude',
    'Predicciones de fraude',
    'Sección para cargar documentos (cargas, liquidaciones, devoluciones, siniestros, GPS, asistencia…) y obtener una predicción de riesgo de fraude por faltantes con IA.',
    'app',
    10,
    true
  )
on conflict (key) do update set
  label = excluded.label,
  description = excluded.description,
  category = excluded.category,
  sort_order = excluded.sort_order,
  updated_at = now();

commit;
