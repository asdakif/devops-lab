import { http } from '@google-cloud/functions-framework';
import { Storage } from '@google-cloud/storage';
import { createHandler } from './summary.js';
const storage = new Storage();
http('taskSummary', createHandler({
  getConfig: () => ({ baseUrl: process.env.API_BASE_URL, token: process.env.API_TOKEN, bucket: process.env.REPORT_BUCKET }),
  saveReport: (bucket, object, report) => storage.bucket(bucket).file(object).save(JSON.stringify(report, null, 2), {
    contentType: 'application/json', resumable: false, preconditionOpts: { ifGenerationMatch: 0 },
  }),
}));
