# Demo data import and file upload

This chapter continues with the EPG demo without adding attachment tables or another upload endpoint. See [the real-data tutorial](tutorial-tasks.md#4-import-repeatable-real-data) for fixture preparation. Here you operate the existing `ExampleAsset` directly.

Complete database migration, accounts, Redis, static build and web launch first. Open:

- [/examples/storage/upload](http://127.0.0.1:17997/examples/storage/upload): Upload records.
- [/examples/storage/lifecycle](http://127.0.0.1:17997/examples/storage/lifecycle): Check, replace, empty and delete files.
- [/examples/storage/api](http://127.0.0.1:17997/examples/storage/api): Call the public Storage API.
- [/examples/forms/upload](http://127.0.0.1:17997/examples/forms/upload): The entrance of the same upload capability under the Forms category, not the second set of implementations.

These operations create or delete actual files and are only tested in your own Demo data and storage directory.

## 1. The model determines where to save the file

The ExampleAsset of [apps/examples/models.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/models.py) declares two file columns, excerpt from the original text:

```python
    document_path: Mapped[str] = file_column(upload_to="examples/assets", storage="default")
    preview_path: Mapped[str | None] = file_column(upload_to="examples/previews", storage="default", nullable=True)
```

The file column is created by `oldman.storage.file_column` and is still a database string column. It records the upload directory and Storage alias. The model saves the logical name returned by Storage, not the absolute path of the local machine, nor the content of the uploaded file.

[Configuration Template](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/data/web_settings.example.yaml) contains:

```yaml
storages:
  default:
    backend: oldman.storage.backends.filesystem.FileSystemStorage
    options:
      location: media
```

When running through run.sh in the demo root, this relative directory resolves to the demo's media directory. Do not add another attachments alias for this chapter. If migrations already ran on first setup, do not generate another initial migration for ExampleAsset.

## 2. Form receives files through the ordinary submission flow

[ExampleAssetForm](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/forms.py) inherits TailwindModelForm:

- `display_name` is required, with a maximum of 160 characters.
- `document_path` accepts txt/pdf up to 1 MiB. Creation requires an upload; editing without an upload preserves the existing file.
- `preview_path` accepts png/jpg/jpeg/webp up to 512 KiB; uploading is optional, and when editing you can check "Clear" to delete an existing preview image.
- `description` is optional.
- Meta.fields exposes only these four fields, rather than exposing all model fields such as project_id to requests.

These are the demo's current field rules, not universal upload limits. Browser accept attributes help select files; server FileSize/FileExtension validators enforce the corresponding checks. Extension validation is not content security scanning.

The page renders this form with `form.render(...)`. The framework renders the upload fields as drop zones where you can drag in or click to choose a file, preview it, and remove it. When editing, the current file is shown, and the optional preview image has a "Clear" checkbox next to it. Submission follows the ordinary Form path, without a separate fetch upload implementation.

## 3. Complete save entry point

The following is the existing complete function in [views/storage.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/views/storage.py). The module already imports db_manager, ExampleAssetForm, CSRF/permission decorators, and response helpers; this is not a standalone script that runs at the top of any file.

```python
@router.post("/examples/storage/assets/create", name="example_asset_create")
@csrf_protect()
@login_required()
async def example_asset_create(request: Request):
    """Save both uploaded fields through the framework write session."""
    async with db_manager.get_session() as session:
        form = ExampleAssetForm.from_request(request, session=session)
        if not await form.validate():
            return json(form.to_api_response().to_dict())
        asset = await form.save(commit=True, session=session)
        asset_id = int(asset.id)
    return form_saved_response(_("Asset uploaded."), url=f"/examples/storage/lifecycle?asset={asset_id}")
```

The form uses in-memory file objects from the request. ModelForm calls Storage using model metadata, obtains the final name, and writes it to the model. `commit=True` does not mean Form ends the outer transaction itself; commit occurs only on normal context exit. The ordinary Form and Page Runner execute Feedback/Redirect in the success response. After redirecting, inspect this actual record's file state.

## 4. Check more than “upload successful”

The lifecycle page reads the current record, then calls [asset_file_states() in services.py](https://github.com/alexliyu7352/oldman-epg-dashboard/blob/main/apps/examples/services.py) to inspect both files. The original function:

```python
async def asset_file_states(asset: ExampleAsset) -> dict[str, dict[str, object]]:
    """Read the real Storage state of both logical file names."""
    storage = storages.using("default")
    states: dict[str, dict[str, object]] = {}
    for field_name in ("document_path", "preview_path"):
        path = getattr(asset, field_name)
        exists = bool(path) and await storage.exists(path)
        info = await storage.stat(path) if exists else None
        states[field_name] = {
            "exists": exists,
            "info": info,
            "path": path,
            "url": media_url(path) if exists else None,
        }
    return states
```

This module imports storages and media_url from `oldman.storage`, and ExampleAsset from the current App. Paths, exists, and stat come from actual storage, rather than assuming file existence because an upload request succeeded.

The demo's /media URL displays its own test files. It is not a private download endpoint enforcing object authorization. Applications handling confidential attachments need download permission checks; do not copy public media URLs as an authorization scheme.

## 5. Test the lifecycle in sequence

1. Create with only a name and no Document upload. A field error should appear, without a new record.
2. Upload a valid small file and optional preview. Saving opens that record's lifecycle page; check both logical names and exists.
3. Only modify the name, do not select new files, both files should be retained.
4. Replace only the preview; the document should remain. After commit, verify that the new preview exists and the current record no longer references the old one.
5. “Clear optional preview” is an explicit demo business operation setting the nullable field to None, rather than a delete checkbox automatically provided by UploadField.
6. Upload a replacement preview through the page's rollback example. It deliberately aborts the transaction after an actual form.save. Verify that the old record and file remain and the unreferenced new file is cleaned up; do not check only the message.
7. Delete the record you created and check that the non-referenced files corresponding to the two fields are processed.
8. Saving oversized files or unsupported extensions should fail. Check browser and backend restrictions separately.

After a transaction ends, the framework checks file references before processing deletion candidates. Do not delete old files before database commit or duplicate this cleanup in demo forms. See [the file-lifecycle reference](../developers/storage.md#model-file-replacement-and-deletion) for raw SQL, bulk operations, concurrency, and exclusive-file constraints. This example does not establish an atomic transaction spanning the filesystem and database.

## 6. Use Storage API directly

Storage API page buttons call `run_storage_api_demo()`, actually checking the following under a fixed demo prefix:

Save → Saving under the same name produces another name → Explicit overwrite → exists/stat/open/read → Delete → Check exists again.

The function owns these demonstration files and cleans them up in finally. It neither scans the entire media directory nor acts as a production file cleanup task. Returned names and read contents come from actual calls, rather than fixed “call successful” placeholders.

Fixture exports contain database fields only. File columns remain logical names; files are not copied. Before importing file-column fixtures elsewhere, prepare matching storage contents and understand that replacement can trigger cleanup. See [JSON data import and export](../developers/fixtures.md).

<!-- source: zh/users/data-and-files.md @ 7439cf99 -->
