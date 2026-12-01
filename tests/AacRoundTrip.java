import android.media.MediaCodec;
import android.media.MediaCodecInfo;
import android.media.MediaFormat;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.List;

public final class AacRoundTrip {
    private static final String AAC = MediaFormat.MIMETYPE_AUDIO_AAC;
    private static final int RATE = 48000;
    private static final int CHANNELS = 2;
    private static final int SAMPLES = 10 * 1024 + 173;

    private record Packet(byte[] bytes, long presentationTimeUs) {}
    private record Result(MediaFormat format, List<Packet> packets) {}

    private static void require(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
    }

    private static Result transcode(String component, MediaFormat format, boolean encoder,
                                    List<Packet> input) throws Exception {
        MediaCodec codec = MediaCodec.createByCodecName(component);
        try {
            codec.configure(format, null, null, encoder ? MediaCodec.CONFIGURE_FLAG_ENCODE : 0);
            codec.start();
            int nextInput = 0;
            MediaFormat outputFormat = null;
            ArrayList<Packet> outputPackets = new ArrayList<>();
            MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
            long deadline = System.nanoTime() + 15_000_000_000L;
            while (System.nanoTime() < deadline) {
                if (nextInput <= input.size()) {
                    int index = codec.dequeueInputBuffer(0);
                    if (index >= 0) {
                        if (nextInput == input.size()) {
                            long eosUs = encoder ? (SAMPLES * 1_000_000L / RATE)
                                    : input.get(input.size() - 1).presentationTimeUs();
                            codec.queueInputBuffer(index, 0, 0, eosUs,
                                    MediaCodec.BUFFER_FLAG_END_OF_STREAM);
                        } else {
                            Packet packet = input.get(nextInput);
                            ByteBuffer buffer = codec.getInputBuffer(index);
                            require(buffer != null && buffer.remaining() >= packet.bytes().length,
                                    "Packet exceeds codec input capacity");
                            buffer.put(packet.bytes());
                            codec.queueInputBuffer(index, 0, packet.bytes().length,
                                    packet.presentationTimeUs(), 0);
                        }
                        nextInput++;
                    }
                }

                int index = codec.dequeueOutputBuffer(info, 10_000);
                if (index == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    outputFormat = codec.getOutputFormat();
                } else if (index >= 0) {
                    if (info.size > 0 && (info.flags & MediaCodec.BUFFER_FLAG_CODEC_CONFIG) == 0) {
                        ByteBuffer buffer = codec.getOutputBuffer(index);
                        require(buffer != null, "Codec returned a null output buffer");
                        byte[] bytes = new byte[info.size];
                        buffer.get(bytes);
                        outputPackets.add(new Packet(bytes, info.presentationTimeUs));
                    }
                    codec.releaseOutputBuffer(index, false);
                    if ((info.flags & MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0) {
                        require(outputFormat != null && !outputPackets.isEmpty(),
                                "Missing output format or payload");
                        return new Result(outputFormat, outputPackets);
                    }
                }
            }
            throw new AssertionError("Timed out waiting for " + component);
        } finally {
            codec.release();
        }
    }

    public static void main(String[] args) throws Exception {
        List<Packet> pcm = new ArrayList<>();
        // Use short writes and a partial final frame to exercise chunking and EOS padding.
        for (int first = 0; first < SAMPLES; first += 397) {
            int frames = Math.min(397, SAMPLES - first);
            ByteBuffer chunk = ByteBuffer.allocate(frames * CHANNELS * Short.BYTES)
                    .order(ByteOrder.LITTLE_ENDIAN);
            for (int sample = first; sample < first + frames; sample++) {
                short value = (short) (12_000 * Math.sin(sample * 2 * Math.PI * 440 / RATE));
                chunk.putShort(value).putShort(value);
            }
            pcm.add(new Packet(chunk.array(), first * 1_000_000L / RATE));
        }

        MediaFormat encoding = MediaFormat.createAudioFormat(AAC, RATE, CHANNELS);
        encoding.setInteger(MediaFormat.KEY_AAC_PROFILE,
                MediaCodecInfo.CodecProfileLevel.AACObjectLC);
        encoding.setInteger(MediaFormat.KEY_BIT_RATE, 96_000);
        Result encoded = transcode("c2.android.aac.encoder", encoding, true, pcm);

        ByteBuffer csd = encoded.format().getByteBuffer("csd-0");
        require(csd != null && csd.remaining() >= 2, "Missing AAC AudioSpecificConfig");
        MediaFormat decoding = MediaFormat.createAudioFormat(AAC, RATE, CHANNELS);
        decoding.setByteBuffer("csd-0", csd);
        Result decoded = transcode("c2.android.aac.decoder", decoding, false, encoded.packets());
        require(decoded.format().getInteger(MediaFormat.KEY_SAMPLE_RATE) == RATE, "Wrong sample rate");
        require(decoded.format().getInteger(MediaFormat.KEY_CHANNEL_COUNT) == CHANNELS,
                "Wrong channel count");

        long count = 0;
        long energy = 0;
        for (Packet packet : decoded.packets()) {
            ByteBuffer data = ByteBuffer.wrap(packet.bytes()).order(ByteOrder.LITTLE_ENDIAN);
            while (data.remaining() >= Short.BYTES) {
                int value = data.getShort();
                energy += (long) value * value;
                count++;
            }
        }
        require(count >= (SAMPLES - 1024L) * CHANNELS, "AAC tail audio was lost");
        require(energy >= count * 1_000_000, "Decoded PCM is silent");
        System.out.println("AAC-LC MediaCodec round trip passed with " + count / CHANNELS + " PCM frames");
    }
}
