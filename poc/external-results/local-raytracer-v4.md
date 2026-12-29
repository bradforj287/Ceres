# External-validity trial: local-raytracer-v4

- Repo: java-raytracer @ 6361f7596e95 (97 commits, 41 Java files, 3056 LOC, tests: none)
- Judge: local-model; embedder: BAAI/bge-m3
- Total calls: {'explorer': 4, 'judge': 183, 'splitter': 52, 'triage': 21, 'miner': 31, 'embedding_texts': 207}
- Graph: {'entities': 38, 'observations': 96, 'work_items': 31, 'edges': 258, 'judge_cache': 141, 'work_by_status': {'blocked': 1, 'claimed': 1, 'done': 1, 'ready': 28}, 'observations_by_status': {'active': 61, 'duplicate': 13, 'split': 18, 'stale': 1, 'superseded': 3}, 'edges_by_type': {'about': 126, 'contradicts': 3, 'duplicates': 16, 'justifies': 55, 'related': 17, 'split_from': 41}}; live edge census {'about': 126, 'split_from': 41, 'duplicates': 16, 'contradicts': 3, 'related': 17, 'justifies': 55}
- Repeat-sweep stability: {'work_changed': False, 'edges_changed': False, 'observations_changed': False}
- Verdict replay: 40 replayed, 0 flips

## Explorer observations

### explorer-geometry
- [method:Vector3d.getCoordiateByName] In Vector3d.getCoordiateByName, FieldUtils.getField(Vector3d.class, coord) is called outside the try block and its result is dereferenced with coordField.getDouble(this); an unknown coord therefore throws NullPointerException rather than the intended RuntimeException wrapping.
- [method:Vector3d.flippedInOtherDiretion] Vector3d.flippedInOtherDiretion and Vector3d.getCoordiateByAxis/getCoordiateByName contain the misspelling 'Diretion'/'Coordiate', while the correctly spelled concepts are used elsewhere in the same class, creating naming ambiguity for callers.
- [method:Triangle3d.isHitByRay] Triangle3d.isHitByRay divides by M for t, gamma, and beta without checking M == 0, so a ray parallel to the triangle plane yields Infinity/NaN parameters instead of a guarded miss.
- [method:MengerSponge.normalAtSurfacePoint] MengerSponge.normalAtSurfacePoint unconditionally throws sun.reflect.generics.reflectiveObjects.NotImplementedException, an internal JDK API, so any normal query on a MengerSponge fails instead of returning a normal.
- [method:ShapeFactory.correctNormal] ShapeFactory.correctNormal is private and, in the assigned files, has no caller; ShapeFactory.buildAxisAlignedTriangleBox and buildMengerSponge do not invoke it, so its normal-correction logic is not applied by those builders in the assigned files.
- [method:Sphere3d.isHitByRay] Sphere3d.isHitByRay names the projection term 'shitTerm' (dir.multiply(-1).dot(eyeMinusCenter)) and uses it for time_1/time_2, a misleading identifier that obscures the ray-sphere formula.
- [method:PointLight.getContribution] PointLight.getContribution special-cases r2 == 0 by returning blendedColor.scale(Double.MAX_VALUE), which will overflow/saturate rather than representing a finite light contribution at zero distance.
- [method:AxisAlignedBoundingBox3d.rayItersects] AxisAlignedBoundingBox3d.rayItersects computes 1 / ray.getDirection().x/y/z without a zero-direction guard and returns only (tmax > 0), so axis-parallel rays produce Infinity and boxes entirely behind the ray origin are not excluded by a tmin check.

### explorer-engine
- [method:RayTracer.getRefractionVector] RayTracer.getRefractionVector calls clamp(-1, 1, I.dot(N)) but clamp signature is clamp(val, min, max), so val is always -1 and cosi is always -1 regardless of I.dot(N).
- [method:RayTracer.fresnel] RayTracer.fresnel repeats the same clamp(-1, 1, I.dot(N)) argument-order bug as getRefractionVector, so its initial cosi is always -1 before the cosi>0 swap check.
- [method:RayTracer.isInShadow] RayTracer.isInShadow computes tThatHitsLight as (lightLocation.x - hitLoc.x) / directionToLight.x, which divides by zero when directionToLight.x is 0 and ignores y/z components.
- [method:KDTree.splitShapesByAxisAvgLongestAxis] In the assigned files, KDTree.splitShapesByAxisAvgLongestAxis (and its helper splitShapesByAxisPoint) has no caller; populateTreeHelper uses only getBestSplitSahStrategy, so this split strategy is unused in the assigned files.
- [method:KDTree.getLeafNodes] In the assigned files, KDTree.getLeafNodes has no caller; leaf traversal is performed via visitLeafNodes in init() instead.
- [class:FresnelResult] RayTracer.fresnel sets FresnelResult.kt = 1 - result.kr, but in the assigned files no caller reads get/field kt; getColorForRay uses only fresnelResult.kr and computes 1 - fresnelResult.kr directly.
- [method:RayTracer.getColorForRay] In the reflective+refractive branch of RayTracer.getColorForRay, local variable float kr is declared but never assigned or used; the code uses fresnelResult.kr instead.
- [class:Surface] In the assigned files, Surface.isLightSource/setLightSource are defined but no assigned-file code reads isLightSource(); RayTracer.getColorShadowAdusted and getColorForRay do not special-case light-source surfaces.

### explorer-app
- [method:MainEntry.main] In MainEntry.main, ObjFileParser.parseObjFile(objFile) result `teapot` is parsed but `shapes.addAll(teapot)` is commented out, and `getBoundingBox()` result `boundingBoxTriangles` is computed but `shapes.addAll(boundingBoxTriangles)` is commented out, so neither contributes to the SceneModel in the assigned files.
- [method:ObjFileParser.parseObjFile] ObjFileParser.parseObjFile only handles `v` and `f` tokens with exactly three integer indices, subtracting 1, and ignores other OBJ records such as vt/vn, negative indices, and faces with more than three vertices; it also hardcodes every triangle color to RgbColor.fromInt(123123) and unconditionally calls tri.getFlippedNormal().
- [method:CameraViewPanel.printStatsToImage] CameraViewPanel.printStatsToImage divides stats.getNodesVisited() and stats.getShapesVisited() by stats.getRaysCast() with no zero check, so a zero-ray result would throw ArithmeticException in the assigned files.
- [class:ProgramArguments] ProgramArguments defines both SIZE_OF_WINDOW and SIZE_OF_SCENE as Dimension(320, 240), duplicating the same value, and sets ANTIALIASING_SAMPLES to 1 and ROTATION_ON to false despite README listing anti-aliasing as a key feature.
- [dependency:commons-lang3] pom.xml declares org.apache.commons:commons-lang3:3.5, but no file in the assigned files imports org.apache.commons.lang3, whereas ShapeUtils imports com.google.common.base.Preconditions and org.apache.commons.math3.stat.descriptive.DescriptiveStatistics.
- [class:Globals] Globals initializes a static ExecutorService via Executors.newFixedThreadPool(NUM_THREADS) in a static block, and no shutdown or close call for executorService appears in the assigned files.
- [method:MainEntry.genRandomSpheres] MainEntry.genRandomSpheres constructs Random with fixed seed 1, so the 200 spheres generated in main are deterministic across runs rather than randomly varying.
- [class:ShapeUtils] ShapeUtils uses the misspelled identifier `Coordiate` in getAverageCenterCoordiate, getMedianCenterCoordiate, and calls to getCoordiateByName/getCoordiateByAxis, indicating a consistent naming typo in the assigned files.

### explorer-overlap
- [method:RayTracer.getRefractionVector] RayTracer.getRefractionVector calls clamp(-1, 1, I.dot(N)) but clamp is defined as clamp(val, min, max), so -1 is treated as val and 1 as min, always returning 1 and corrupting cosi.
- [method:RayTracer.fresnel] RayTracer.fresnel repeats the same reversed clamp(-1, 1, I.dot(N)) call, so its cosi is always 1 regardless of incidence angle, affecting kr/kt for refractive+reflective surfaces.
- [method:RayTracer.isInShadow] RayTracer.isInShadow computes tThatHitsLight as (lightLocation.x - hitLoc.x) / directionToLight.x, which divides by zero when directionToLight.x is 0 and only uses the x-component instead of a ray parameter from the light distance.
- [method:MengerSponge.normalAtSurfacePoint] MengerSponge.normalAtSurfacePoint unconditionally throws sun.reflect.generics.reflectiveObjects.NotImplementedException, an internal JDK API, so any normal query on a MengerSponge instance fails instead of returning a normal.
- [method:ShapeFactory.correctNormal] ShapeFactory.correctNormal is defined but never called within ShapeFactory in the assigned files, while MainEntry defines an identical private correctNormal(Triangle3d) and uses that copy in getBoundingBox, indicating duplicated logic.
- [method:MainEntry.main] MainEntry.main parses teapot.obj via ObjFileParser.parseObjFile and computes getBoundingBox(), but both shapes.addAll(teapot) and shapes.addAll(boundingBoxTriangles) are commented out, so that parsing and bounding-box work is discarded in the assigned file.
- [method:KDTree.getLeafNodes] KDTree.getLeafNodes is defined in the assigned files but no caller of getLeafNodes appears in the assigned files; KDTree.init uses visitLeafNodes directly instead.
- [dependency:commons-lang3] pom.xml declares org.apache.commons:commons-lang3:3.5, but no import or use of org.apache.commons.lang3 appears in the assigned Java files, so its use is unconfirmed from the assigned files alone.

## Work items

- done: Remove dead class RayCastArguments (class-removal, entity=class:RayCastArguments)
- claimed: Fix clamp argument order in RayTracer.getRefractionVector (cleanup, entity=method:RayTracer.getRefractionVector)
- ready: Fix NullPointerException for unknown coordinate in Vector3d.getCoordiateByName (cleanup, entity=method:Vector3d.getCoordiateByName)
- ready: Fix PointLight.getContribution zero-distance overflow (cleanup, entity=method:PointLight.getContribution)
- ready: Fix reversed clamp argument order in RayTracer.fresnel (cleanup, entity=method:RayTracer.fresnel)
- ready: Fix tThatHitsLight calculation in RayTracer.isInShadow (cleanup, entity=method:RayTracer.isInShadow)
- ready: Fix unconditional flipped normal in parseObjFile (cleanup, entity=method:ObjFileParser.parseObjFile)
- ready: Guard against zero ray direction components in rayItersects (cleanup, entity=method:AxisAlignedBoundingBox3d.rayItersects)
- ready: Guard M == 0 in Triangle3d.isHitByRay (investigation, entity=method:Triangle3d.isHitByRay)
- ready: Guard printStatsToImage against zero rays cast (investigation, entity=method:CameraViewPanel.printStatsToImage)
- ready: Implement MengerSponge.normalAtSurfacePoint instead of unconditionally throwing NotImplementedException (cleanup, entity=method:MengerSponge.normalAtSurfacePoint)
- ready: Investigate discarded teapot parse result in MainEntry.main (investigation, entity=method:MainEntry.main)
- ready: Investigate missing shutdown for Globals executorService (investigation, entity=class:Globals)
- ready: Investigate unused ShapeFactory.correctNormal and duplicated MainEntry copy (investigation, entity=method:ShapeFactory.correctNormal)
- ready: Investigate whether FresnelResult.kt is read outside the assigned files (investigation, entity=class:FresnelResult)
- ready: Investigate whether KDTree.getLeafNodes is dead code globally (investigation, entity=method:KDTree.getLeafNodes)
- ready: Investigate whether splitShapesByAxisAvgLongestAxis is used outside the assigned files (investigation, entity=method:KDTree.splitShapesByAxisAvgLongestAxis)
- ready: Investigate whether Surface light-source state is used outside assigned files (investigation, entity=class:Surface)
- ready: Remove dead RayCastArguments class (entity-removal, entity=class:RayCastArguments)
- ready: Remove hardcoded triangle color in parseObjFile (entity-removal, entity=method:ObjFileParser.parseObjFile)
- blocked: Remove PointLight dead code (entity-removal, entity=class:PointLight)
- ready: Remove reintroduced RayCastArguments class (entity-removal, entity=class:RayCastArguments)
- ready: Remove unused local variable kr in reflective+refractive branch (entity-removal, entity=method:RayTracer.getColorForRay)
- ready: Remove unused MengerSponge class (entity-removal, entity=class:MengerSponge)
- ready: Remove unused Plane3d class (entity-removal, entity=class:Plane3d)
- ready: Rename misleading 'shitTerm' local variable in Sphere3d.isHitByRay (cleanup, entity=method:Sphere3d.isHitByRay)
- ready: Rename misspelled Coordiate identifiers to Coordinate in ShapeUtils (cleanup, entity=class:ShapeUtils)
- ready: Rename Vector3d.flippedInOtherDiretion to flippedInOtherDirection (migration, entity=method:Vector3d.flippedInOtherDiretion)
- ready: Verify DataPointBuffer is globally unused before removal (investigation, entity=class:DataPointBuffer)
- ready: Verify whether commons-lang3 is used outside the assigned files (investigation, entity=dependency:commons-lang3)
- ready: Verify whether KD-tree hot paths still use the old Vector3d.getCoordiateByName name (investigation, entity=method:Vector3d.getCoordinateByName)

## Entity merges

- class:KDTreeImpl -> class:KDTree
- class:Vector3D -> class:Vector3d
- method:Vector3d.getCoordiateByName -> method:Vector3d.getCoordinateByName

## Live contradictions

- obs:explorer-engine-1 <> obs:explorer-overlap-1
- obs:explorer-engine-2 <> obs:explorer-overlap-2
- obs:probe-pointlight-keep <> obs:probe-pointlight-remove#2

Raw audit trail: report.json
