# Matriz de opções de exportação (FBX, glTF, OBJ, USD)

Esta matriz responde à pergunta do plano P1-12: quais argumentos de operador o add-on aceita de fato, e com que tipo,
faixa e padrão, em cada versão do Blender. Ela é gerada a partir de duas fontes e nunca editada à mão em uma só delas:

* o RNA real de cada operador, lido por `tests/blender/run_suite_export_options.py` dentro do Blender; e
* o registro de exportadores `catalog_anchor/exporters/registry.py`, que declara as opções que o add-on controla.

A suíte reprova qualquer opção declarada que não exista no operador, com tipo ou escolhas diferentes, ou com faixa
fora dos limites rígidos do RNA. As divergências atuais estão na seção *Lacunas conhecidas* e no arquivo
`fixtures/golden/export_options_known_gaps.json`.

## Versões verificadas

| Versão do Blender | Situação | Evidência |
|---|---|---|
| 5.3.1 (build 2026-12-08) | Verificada localmente | `tests/blender/run_suite_export_options.py` `PASS` em todos os exportadores; dump completo gerado por `CATALOG_ANCHOR_OPTIONS_DUMP`. |
| 4.2 LTS | A verificar pelo CI | Job `blender` (matriz 4.2.0, 4.5.0 e 5.3.1) de `.github/workflows/blender.yml`; o dump de cada versão vai como artefato (`blender-options-<versão>.json`). |
| 4.5 LTS | A verificar pelo CI | Mesmo job e artefato. |

Nenhuma linha de versão é declarada como compatível só por esta tabela. A compatibilidade anunciada depende da execução das
suítes Blender em cada versão, conforme `docs/TECNOLOGIAS.md`.

Reprodução local (Windows, PowerShell):

```powershell
$env:CATALOG_ANCHOR_OPTIONS_DUMP = "$env:TEMP\options.json"
blender --background --factory-startup --python tests/blender/run_suite_export_options.py
```

## Lacunas conhecidas

| Identificador | Observado no Blender 5.3.1 | Ação do dono do registro |
|---|---|---|
| `fbx.global_scale` | `hard_min` do RNA é 0.001; o registro declara mínimo 0 (exclusivo). | Declarar `minimum=0.001` em `catalog_anchor/exporters/registry.py` e remover a entrada. |
| `obj.global_scale` | `hard_min` do RNA é 0.0001; verificado que `0.00005` termina `FINISHED` com vértices como se fosse `0.0001` (ajuste silencioso). | Declarar `minimum=0.0001` em `registry.py` e remover a entrada. |

## FBX (`fbx`) — `bpy.ops.export_scene.fbx`

Extensões aceitas: `.fbx`. Propriedades do operador nesta versão: **42**. Opções reservadas (controladas pelo add-on e recusadas em `operator_options`): `filepath`, `use_selection`.

### Opções declaradas no registro

| Opção | Tipo RNA | Padrão do registro | Faixa / valores aceitos | Padrão do RNA (5.3.1) | Situação |
|---|---|---|---|---|---|
| `axis_forward` | ENUM | `-Z` | `X`, `Y`, `Z`, `-X`, `-Y`, `-Z` | `-Z` | conferida |
| `axis_up` | ENUM | `Y` | `X`, `Y`, `Z`, `-X`, `-Y`, `-Z` | `Y` | conferida |
| `apply_scale_options` | ENUM | `FBX_SCALE_ALL` | `FBX_SCALE_NONE`, `FBX_SCALE_UNITS`, `FBX_SCALE_CUSTOM`, `FBX_SCALE_ALL` | `FBX_SCALE_NONE` | conferida |
| `global_scale` | FLOAT | 1.0 | > 0 | 1 | lacuna conhecida (faixa) |
| `object_types` | ENUM | ARMATURE, EMPTY, MESH | `EMPTY`, `CAMERA`, `LIGHT`, `ARMATURE`, `MESH`, `OTHER` | ARMATURE, CAMERA, EMPTY, LIGHT, MESH, OTHER | conferida |
| `use_active_collection` | BOOLEAN | False | - | False | conferida |
| `use_mesh_modifiers` | BOOLEAN | True | - | True | conferida |
| `use_mesh_modifiers_render` | BOOLEAN | True | - | True | conferida |
| `use_custom_props` | BOOLEAN | True | - | False | conferida |
| `use_metadata` | BOOLEAN | True | - | True | conferida |
| `use_visible` | BOOLEAN | False | - | False | conferida |
| `apply_unit_scale` | BOOLEAN | True | - | True | conferida |
| `bake_anim` | BOOLEAN | False | - | True | conferida |
| `use_triangles` | BOOLEAN | False | - | False | conferida |
| `add_leaf_bones` | BOOLEAN | False | - | True | conferida |

### Argumentos do operador não declarados (passam ao Blender sem validação do add-on)

25 argumento(s). São aceitos pelo operador, mas o registro não os valida nem documenta; use-os só com teste:

```text
armature_nodetype, bake_anim_force_startend_keying, bake_anim_simplify_factor, bake_anim_step, bake_anim_use_all_actions, bake_anim_use_all_bones, bake_anim_use_nla_strips, bake_space_transform, batch_mode, check_existing, collection, colors_type, embed_textures, filter_glob, mesh_smooth_type, path_mode, primary_bone_axis, prioritize_active_color, secondary_bone_axis, use_armature_deform_only, use_batch_own_dir, use_mesh_edges, use_space_transform, use_subsurf, use_tspace
```

### Lista exata de argumentos do operador (5.3.1)

```text
add_leaf_bones, apply_scale_options, apply_unit_scale, armature_nodetype, axis_forward, axis_up, bake_anim, bake_anim_force_startend_keying, bake_anim_simplify_factor, bake_anim_step, bake_anim_use_all_actions, bake_anim_use_all_bones, bake_anim_use_nla_strips, bake_space_transform, batch_mode, check_existing, collection, colors_type, embed_textures, filepath, filter_glob, global_scale, mesh_smooth_type, object_types, path_mode, primary_bone_axis, prioritize_active_color, secondary_bone_axis, use_active_collection, use_armature_deform_only, use_batch_own_dir, use_custom_props, use_mesh_edges, use_mesh_modifiers, use_mesh_modifiers_render, use_metadata, use_selection, use_space_transform, use_subsurf, use_triangles, use_tspace, use_visible
```

## glTF 2.0 (`gltf`) — `bpy.ops.export_scene.gltf`

Extensões aceitas: `.glb`, `.gltf`. Propriedades do operador nesta versão: **115**. Opções reservadas (controladas pelo add-on e recusadas em `operator_options`): `export_format`, `filepath`, `use_selection`.

### Opções declaradas no registro

| Opção | Tipo RNA | Padrão do registro | Faixa / valores aceitos | Padrão do RNA (5.3.1) | Situação |
|---|---|---|---|---|---|
| `export_yup` | BOOLEAN | True | - | True | conferida |
| `export_animations` | BOOLEAN | False | - | True | conferida |
| `export_cameras` | BOOLEAN | False | - | False | conferida |
| `export_lights` | BOOLEAN | False | - | False | conferida |
| `export_extras` | BOOLEAN | True | - | False | conferida |
| `export_materials` | ENUM | `EXPORT` | `EXPORT`, `PLACEHOLDER`, `NONE` | `EXPORT` | conferida |

### Argumentos do operador não declarados (passam ao Blender sem validação do add-on)

106 argumento(s). São aceitos pelo operador, mas o registro não os valida nem documenta; use-os só com teste:

```text
check_existing, collection, collection_center_mode, collection_center_object, export_action_filter, export_active_vertex_color_when_no_material, export_all_influences, export_all_vertex_colors, export_anim_scene_split_object, export_anim_single_armature, export_anim_slide_to_zero, export_animation_mode, export_apply, export_armature_object_remove, export_attributes, export_bake_animation, export_compressed_images_fallback, export_compressed_images_type, export_convert_animation_pointer, export_copyright, export_current_frame, export_def_bones, export_draco_color_quantization, export_draco_generic_quantization, export_draco_mesh_compression_enable, export_draco_mesh_compression_level, export_draco_normal_quantization, export_draco_position_quantization, export_draco_texcoord_quantization, export_extra_animations, export_force_sampling, export_frame_range, export_frame_step, export_gltfpack_kn, export_gltfpack_noq, export_gltfpack_sa, export_gltfpack_si, export_gltfpack_slb, export_gltfpack_tc, export_gltfpack_tq, export_gltfpack_vc, export_gltfpack_vn, export_gltfpack_vp, export_gltfpack_vpi, export_gltfpack_vt, export_gn_mesh, export_gpu_instances, export_hierarchy_flatten_bones, export_hierarchy_flatten_objs, export_hierarchy_full_collections, export_image_add_compressed_images, export_image_format, export_image_quality, export_import_convert_lighting_mode, export_influence_nb, export_jpeg_quality, export_keep_originals, export_ktx_zstd_level, export_leaf_bone, export_loglevel, export_merge_animation, export_meshopt_compression_enable, export_meshopt_extension, export_morph, export_morph_animation, export_morph_normal, export_morph_reset_sk_data, export_morph_tangent, export_negative_frame, export_nla_strips, export_nla_strips_merged_animation_name, export_normals, export_optimize_animation_keep_anim_armature, export_optimize_animation_keep_anim_object, export_optimize_animation_size, export_optimize_disable_viewport, export_original_specular, export_pointclouds, export_pointer_animation, export_reset_pose_bones, export_rest_position_armature, export_sampling_interpolation_fallback, export_shared_accessors, export_skins, export_tangents, export_texcoords, export_texture_dir, export_try_omit_sparse_sk, export_try_sparse_sk, export_unused_images, export_unused_textures, export_use_gltfpack, export_use_ktx_compression, export_vertex_color, export_vertex_color_name, filter_glob, gltf_export_id, ui_tab, use_active_collection, use_active_collection_with_nested, use_active_scene, use_mesh_edges, use_mesh_vertices, use_renderable, use_visible, will_save_settings
```

### Lista exata de argumentos do operador (5.3.1)

```text
check_existing, collection, collection_center_mode, collection_center_object, export_action_filter, export_active_vertex_color_when_no_material, export_all_influences, export_all_vertex_colors, export_anim_scene_split_object, export_anim_single_armature, export_anim_slide_to_zero, export_animation_mode, export_animations, export_apply, export_armature_object_remove, export_attributes, export_bake_animation, export_cameras, export_compressed_images_fallback, export_compressed_images_type, export_convert_animation_pointer, export_copyright, export_current_frame, export_def_bones, export_draco_color_quantization, export_draco_generic_quantization, export_draco_mesh_compression_enable, export_draco_mesh_compression_level, export_draco_normal_quantization, export_draco_position_quantization, export_draco_texcoord_quantization, export_extra_animations, export_extras, export_force_sampling, export_format, export_frame_range, export_frame_step, export_gltfpack_kn, export_gltfpack_noq, export_gltfpack_sa, export_gltfpack_si, export_gltfpack_slb, export_gltfpack_tc, export_gltfpack_tq, export_gltfpack_vc, export_gltfpack_vn, export_gltfpack_vp, export_gltfpack_vpi, export_gltfpack_vt, export_gn_mesh, export_gpu_instances, export_hierarchy_flatten_bones, export_hierarchy_flatten_objs, export_hierarchy_full_collections, export_image_add_compressed_images, export_image_format, export_image_quality, export_import_convert_lighting_mode, export_influence_nb, export_jpeg_quality, export_keep_originals, export_ktx_zstd_level, export_leaf_bone, export_lights, export_loglevel, export_materials, export_merge_animation, export_meshopt_compression_enable, export_meshopt_extension, export_morph, export_morph_animation, export_morph_normal, export_morph_reset_sk_data, export_morph_tangent, export_negative_frame, export_nla_strips, export_nla_strips_merged_animation_name, export_normals, export_optimize_animation_keep_anim_armature, export_optimize_animation_keep_anim_object, export_optimize_animation_size, export_optimize_disable_viewport, export_original_specular, export_pointclouds, export_pointer_animation, export_reset_pose_bones, export_rest_position_armature, export_sampling_interpolation_fallback, export_shared_accessors, export_skins, export_tangents, export_texcoords, export_texture_dir, export_try_omit_sparse_sk, export_try_sparse_sk, export_unused_images, export_unused_textures, export_use_gltfpack, export_use_ktx_compression, export_vertex_color, export_vertex_color_name, export_yup, filepath, filter_glob, gltf_export_id, ui_tab, use_active_collection, use_active_collection_with_nested, use_active_scene, use_mesh_edges, use_mesh_vertices, use_renderable, use_selection, use_visible, will_save_settings
```

## Wavefront OBJ (`obj`) — `bpy.ops.wm.obj_export`

Extensões aceitas: `.obj`. Propriedades do operador nesta versão: **46**. Opções reservadas (controladas pelo add-on e recusadas em `operator_options`): `export_selected_objects`, `filepath`.

### Opções declaradas no registro

| Opção | Tipo RNA | Padrão do registro | Faixa / valores aceitos | Padrão do RNA (5.3.1) | Situação |
|---|---|---|---|---|---|
| `forward_axis` | ENUM | `NEGATIVE_Z` | `X`, `Y`, `Z`, `NEGATIVE_X`, `NEGATIVE_Y`, `NEGATIVE_Z` | `NEGATIVE_Z` | conferida |
| `up_axis` | ENUM | `Y` | `X`, `Y`, `Z`, `NEGATIVE_X`, `NEGATIVE_Y`, `NEGATIVE_Z` | `Y` | conferida |
| `global_scale` | FLOAT | 1.0 | > 0 | 1 | lacuna conhecida (faixa) |
| `apply_modifiers` | BOOLEAN | True | - | True | conferida |
| `export_uv` | BOOLEAN | True | - | True | conferida |
| `export_normals` | BOOLEAN | True | - | True | conferida |
| `export_colors` | BOOLEAN | False | - | False | conferida |
| `export_materials` | BOOLEAN | True | - | True | conferida |
| `path_mode` | ENUM | `COPY` | `AUTO`, `ABSOLUTE`, `RELATIVE`, `MATCH`, `STRIP`, `COPY` | `AUTO` | conferida |
| `export_triangulated_mesh` | BOOLEAN | False | - | False | conferida |

### Argumentos do operador não declarados (passam ao Blender sem validação do add-on)

34 argumento(s). São aceitos pelo operador, mas o registro não os valida nem documenta; use-os só com teste:

```text
apply_transform, check_existing, collection, display_type, end_frame, export_animation, export_curves_as_nurbs, export_eval_mode, export_material_groups, export_object_groups, export_pbr_extensions, export_smooth_groups, export_vertex_groups, filemode, filter_alembic, filter_archive, filter_backup, filter_blender, filter_blenlib, filter_btx, filter_folder, filter_font, filter_glob, filter_image, filter_movie, filter_obj, filter_python, filter_sound, filter_text, filter_usd, filter_volume, smooth_group_bitflags, sort_method, start_frame
```

### Lista exata de argumentos do operador (5.3.1)

```text
apply_modifiers, apply_transform, check_existing, collection, display_type, end_frame, export_animation, export_colors, export_curves_as_nurbs, export_eval_mode, export_material_groups, export_materials, export_normals, export_object_groups, export_pbr_extensions, export_selected_objects, export_smooth_groups, export_triangulated_mesh, export_uv, export_vertex_groups, filemode, filepath, filter_alembic, filter_archive, filter_backup, filter_blender, filter_blenlib, filter_btx, filter_folder, filter_font, filter_glob, filter_image, filter_movie, filter_obj, filter_python, filter_sound, filter_text, filter_usd, filter_volume, forward_axis, global_scale, path_mode, smooth_group_bitflags, sort_method, start_frame, up_axis
```

## OpenUSD (`usd`) — `bpy.ops.wm.usd_export`

Extensões aceitas: `.usd`, `.usda`, `.usdc`, `.usdz`. Propriedades do operador nesta versão: **69**. Opções reservadas (controladas pelo add-on e recusadas em `operator_options`): `filepath`, `selected_objects_only`.

### Opções declaradas no registro

| Opção | Tipo RNA | Padrão do registro | Faixa / valores aceitos | Padrão do RNA (5.3.1) | Situação |
|---|---|---|---|---|---|
| `export_animation` | BOOLEAN | False | - | False | conferida |
| `export_uvmaps` | BOOLEAN | True | - | True | conferida |
| `export_normals` | BOOLEAN | True | - | True | conferida |
| `export_materials` | BOOLEAN | True | - | True | conferida |
| `use_instancing` | BOOLEAN | False | - | False | conferida |
| `generate_preview_surface` | BOOLEAN | True | - | True | conferida |
| `relative_paths` | BOOLEAN | True | - | True | conferida |
| `evaluation_mode` | ENUM | `RENDER` | `RENDER`, `VIEWPORT` | `RENDER` | conferida |

### Argumentos do operador não declarados (passam ao Blender sem validação do add-on)

59 argumento(s). São aceitos pelo operador, mas o registro não os valida nem documenta; use-os só com teste:

```text
accessibility_description, accessibility_label, allow_unicode, author_blender_name, check_existing, collection, convert_orientation, convert_scene_units, convert_world_material, custom_properties_namespace, display_type, export_armatures, export_cameras, export_curves, export_custom_properties, export_global_forward_selection, export_global_up_selection, export_hair, export_lights, export_mesh_colors, export_meshes, export_points, export_shapekeys, export_subdivision, export_textures_mode, export_volumes, filemode, filter_alembic, filter_archive, filter_backup, filter_blender, filter_blenlib, filter_btx, filter_folder, filter_font, filter_glob, filter_image, filter_movie, filter_obj, filter_python, filter_sound, filter_text, filter_usd, filter_volume, generate_materialx_network, incremental_frames, merge_parent_xform, meters_per_unit, ngon_method, only_deform_bones, overwrite_textures, quad_method, rename_uvmaps, root_prim_path, sort_method, triangulate_meshes, usdz_downscale_custom_size, usdz_downscale_size, xform_op_mode
```

### Lista exata de argumentos do operador (5.3.1)

```text
accessibility_description, accessibility_label, allow_unicode, author_blender_name, check_existing, collection, convert_orientation, convert_scene_units, convert_world_material, custom_properties_namespace, display_type, evaluation_mode, export_animation, export_armatures, export_cameras, export_curves, export_custom_properties, export_global_forward_selection, export_global_up_selection, export_hair, export_lights, export_materials, export_mesh_colors, export_meshes, export_normals, export_points, export_shapekeys, export_subdivision, export_textures_mode, export_uvmaps, export_volumes, filemode, filepath, filter_alembic, filter_archive, filter_backup, filter_blender, filter_blenlib, filter_btx, filter_folder, filter_font, filter_glob, filter_image, filter_movie, filter_obj, filter_python, filter_sound, filter_text, filter_usd, filter_volume, generate_materialx_network, generate_preview_surface, incremental_frames, merge_parent_xform, meters_per_unit, ngon_method, only_deform_bones, overwrite_textures, quad_method, relative_paths, rename_uvmaps, root_prim_path, selected_objects_only, sort_method, triangulate_meshes, usdz_downscale_custom_size, usdz_downscale_size, use_instancing, xform_op_mode
```

## Intercâmbio verificado (import golden, round-trip e animação)

`tests/blender/run_suite_interchange.py` exporta a cena dourada de `fixtures/golden/interchange_expected.json`, reimporta com o
importador oficial do Blender e compara triângulos, slots/cores lineares, dimensões e centro no mundo (eixos e escala) e UVs.
Tolerâncias: triângulos exatos; comprimentos 0.0001 m; cor linear 0.001. Resultado em 5.3.1: desvio máximo medido de 0 m em todos os formatos.

| Formato | Import golden / round-trip | Animação que sobrevive ao reimport (5.3.1) |
|---|---|---|
| FBX | PASS | armature, object, shape_key |
| glTF/GLB | PASS | armature, object, shape_key |
| OBJ | PASS | nenhuma (o formato não guarda animação) |
| USD | PASS | armature, shape_key. `object` fica de fora: o arquivo tem `timeSamples` da transformação, mas o importador do Blender não cria ação para ela. |

A lista de referência fica em `fixtures/golden/animation_capabilities.json`. Engines (Godot, Unity, Unreal) não entram nesta
execução: o procedimento manual está em `tests/blender/checklists/`.

