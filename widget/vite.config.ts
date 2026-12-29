import { defineConfig } from 'vite';

export default defineConfig({
  input: ['./src/s3-file-input.ts', './src/s3-file-input.css'],
  build: {
    lib: {
      // The S3FileInput widget loads this with a 'type="module"' script tag
      formats: ['es'],
      // The output files are named after the inputs
    },
    // Emit the stylesheet input as its own file, which library mode otherwise disallows
    cssCodeSplit: true,
    outDir: '../s3_file_field/static/s3_file_field',
    // The outDir is outside the project root, so Vite won't empty it by default
    emptyOutDir: true,
  },
});
