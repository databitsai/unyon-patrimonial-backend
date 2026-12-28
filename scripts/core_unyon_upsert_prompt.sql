-- =====================================================================
-- CORE-UNYON · helper temporal de alta de prompts (re-ejecutable)
-- Copia sin cambios de unyon-core-backend/docs/INTEGRACION_PROMPTS.md, sección 4.
-- upsert_prompt(app_key, app_name, service_key, service_name,
--               prompt_key, prompt_name, subprompt_key|null, subprompt_name|null,
--               content|null, notes)
-- content = null → solo crea la estructura (p. ej. prompt raíz agrupador)
-- =====================================================================
create or replace function pg_temp.upsert_prompt(
  p_app_key text, p_app_name text,
  p_service_key text, p_service_name text,
  p_prompt_key text, p_prompt_name text,
  p_sub_key text, p_sub_name text,
  p_content text,
  p_notes text default 'Migrado desde prompts estáticos'
) returns text language plpgsql as $$
declare
  v_app uuid; v_service uuid; v_root uuid; v_target uuid;
  v_version public.prompt_versions%rowtype;
  v_label text := concat_ws('/', p_app_key, p_service_key, p_prompt_key, p_sub_key);
begin
  insert into public.apps (app_key, name) values (p_app_key, p_app_name)
    on conflict (app_key) do nothing;
  select id into v_app from public.apps where app_key = p_app_key;

  insert into public.app_services (app_id, service_key, name) values (v_app, p_service_key, p_service_name)
    on conflict (app_id, service_key) do nothing;
  select id into v_service from public.app_services where app_id = v_app and service_key = p_service_key;

  select id into v_root from public.prompts
   where service_id = v_service and parent_id is null and prompt_key = p_prompt_key;
  if v_root is null then
    insert into public.prompts (service_id, prompt_key, name) values (v_service, p_prompt_key, p_prompt_name)
      returning id into v_root;
  end if;
  v_target := v_root;

  if p_sub_key is not null then
    select id into v_target from public.prompts where parent_id = v_root and prompt_key = p_sub_key;
    if v_target is null then
      insert into public.prompts (service_id, parent_id, prompt_key, name)
        values (v_service, v_root, p_sub_key, coalesce(p_sub_name, p_sub_key)) returning id into v_target;
    end if;
  end if;

  if p_content is null then
    return v_label || ': estructura lista (sin contenido)';
  end if;

  select * into v_version from public.prompt_versions where prompt_id = v_target and is_active;
  if found and v_version.content = p_content then
    return format('%s: sin cambios (v%s)', v_label, v_version.version);
  end if;

  insert into public.prompt_versions (prompt_id, content, notes) values (v_target, p_content, p_notes)
    returning * into v_version;
  perform public.set_prompt_version_active(v_version.id, true);
  return format('%s: v%s creada y activada', v_label, v_version.version);
end $$;
