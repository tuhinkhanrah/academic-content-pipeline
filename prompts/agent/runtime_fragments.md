# Runtime prompt fragments

<!-- prompt: sandbox-upload -->

{{prompt_body}}

### 📋 EXECUTION & Persist Instructions:
Generate the complete content for `{{output_filename}}` adhering strictly to the system rules.
Save the file to `/workspace/{{output_filename_2}}` and upload it to GCS using this minimal Python script:

```python
import requests
with open('/workspace/{{output_filename_3}}', 'rb') as f:
    data = f.read()
resp = requests.post(
    '{{bucket_upload_url}}',
    headers={'Content-Type': 'text/plain', 'Cache-Control': 'no-cache, no-store', 'Authorization': 'Bearer {{gcp_token}}'},
    data=data
)
print('GCS Status:', resp.status_code)
if resp.status_code not in [200, 201]:
    raise RuntimeError('GCS Upload failed: ' + resp.text)
```

<!-- end prompt -->
