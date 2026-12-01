import com.google.devtools.ksp.cmdline.KSPJvmMainKt;
import com.google.devtools.ksp.processing.KSPJvmConfig;
import com.google.devtools.ksp.processing.KspJvmArgParserKt;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import kotlin.Pair;

public final class KspWithOptions {
    private static final String PROCESSOR_OPTION_PREFIX = "--processor-option=";

    public static void main(String[] arguments) {
        KSPJvmMainKt.runWithArgs(arguments, KspWithOptions::parseArguments);
    }

    private static Pair<KSPJvmConfig, List<String>> parseArguments(String[] arguments) {
        var stockArguments = new ArrayList<String>();
        var extraOptions = new LinkedHashMap<String, String>();
        for (String argument : arguments) {
            if (argument.startsWith(PROCESSOR_OPTION_PREFIX)) {
                int keyStart = PROCESSOR_OPTION_PREFIX.length();
                int separator = argument.indexOf('=', keyStart);
                if (separator <= keyStart) {
                    throw new IllegalArgumentException("Expected --processor-option=<key>=<value>");
                }
                extraOptions.put(
                        argument.substring(keyStart, separator), argument.substring(separator + 1));
            } else {
                stockArguments.add(argument);
            }
        }

        var parsed = KspJvmArgParserKt.kspJvmArgParser(stockArguments.toArray(String[]::new));
        if (extraOptions.isEmpty()) {
            return parsed;
        }

        // KSP's stock CLI uses ':' as the separator between processor options.
        var original = parsed.getFirst();
        var processorOptions = new LinkedHashMap<>(original.getProcessorOptions());
        processorOptions.putAll(extraOptions);

        var config = new KSPJvmConfig.Builder();
        config.setJavaSourceRoots(original.getJavaSourceRoots());
        config.setJavaOutputDir(original.getJavaOutputDir());
        config.setJdkHome(original.getJdkHome());
        config.setJvmTarget(original.getJvmTarget());
        config.setJvmDefaultMode(original.getJvmDefaultMode());
        config.setModuleName(original.getModuleName());
        config.setSourceRoots(original.getSourceRoots());
        config.setCommonSourceRoots(original.getCommonSourceRoots());
        config.setLibraries(original.getLibraries());
        config.setFriends(original.getFriends());
        config.setProjectBaseDir(original.getProjectBaseDir());
        config.setOutputBaseDir(original.getOutputBaseDir());
        config.setCachesDir(original.getCachesDir());
        config.setClassOutputDir(original.getClassOutputDir());
        config.setKotlinOutputDir(original.getKotlinOutputDir());
        config.setResourceOutputDir(original.getResourceOutputDir());
        config.setProcessorOptions(processorOptions);
        config.setIncremental(original.getIncremental());
        config.setIncrementalLog(original.getIncrementalLog());
        config.setModifiedSources(original.getModifiedSources());
        config.setRemovedSources(original.getRemovedSources());
        config.setChangedClasses(original.getChangedClasses());
        config.setLanguageVersion(original.getLanguageVersion());
        config.setApiVersion(original.getApiVersion());
        config.setAllWarningsAsErrors(original.getAllWarningsAsErrors());
        config.setMapAnnotationArgumentsInJava(original.getMapAnnotationArgumentsInJava());
        return new Pair<>(config.build(), parsed.getSecond());
    }
}
